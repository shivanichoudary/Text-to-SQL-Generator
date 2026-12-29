"""Immutable schema contracts and parsers for compact text and CREATE TABLE DDL."""

import re
from dataclasses import dataclass

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError


class SchemaParseError(ValueError):
    """Raised when user-provided schema text is invalid or unsupported."""


@dataclass(frozen=True)
class ColumnSchema:
    name: str
    data_type: str | None = None


@dataclass(frozen=True)
class TableSchema:
    name: str
    columns: tuple[ColumnSchema, ...]


@dataclass(frozen=True)
class ForeignKeySchema:
    """An explicitly declared mapping from source columns to target columns."""

    source_table: str
    source_columns: tuple[str, ...]
    target_table: str
    target_columns: tuple[str, ...]


@dataclass(frozen=True)
class DatabaseSchema:
    tables: tuple[TableSchema, ...]
    foreign_keys: tuple[ForeignKeySchema, ...] = ()


_TABLE_DECLARATION = re.compile(
    r"^\s*table\s+([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)\s*$",
    re.IGNORECASE,
)
_CREATE_TABLE = re.compile(r"^\s*create\s+table\b", re.IGNORECASE | re.MULTILINE)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _split_column_declarations(column_text: str, line_number: int) -> list[str]:
    """Split simple-format columns on commas outside type parentheses."""
    declarations: list[str] = []
    start = 0
    parenthesis_depth = 0

    for index, character in enumerate(column_text):
        if character == "(":
            parenthesis_depth += 1
        elif character == ")":
            parenthesis_depth -= 1
            if parenthesis_depth < 0:
                raise SchemaParseError(
                    f"line {line_number}: unexpected closing parenthesis in columns"
                )
        elif character == "," and parenthesis_depth == 0:
            declarations.append(column_text[start:index])
            start = index + 1

    if parenthesis_depth != 0:
        raise SchemaParseError(
            f"line {line_number}: unbalanced parentheses in column types"
        )

    declarations.append(column_text[start:])
    return declarations


def _identifier_name(node: exp.Expression, context: str) -> str:
    if not isinstance(node, exp.Identifier):
        raise SchemaParseError(f"{context} must be a simple identifier")
    name = node.name
    if not _IDENTIFIER.fullmatch(name):
        raise SchemaParseError(f"{context} '{name}' is not a supported identifier")
    return name


def _table_name(table_node: exp.Expression, context: str) -> str:
    if not isinstance(table_node, exp.Table):
        raise SchemaParseError(f"{context} must name a table")
    if table_node.args.get("db") is not None or table_node.args.get("catalog") is not None:
        raise SchemaParseError(
            f"{context} cannot use database- or catalog-qualified table names"
        )
    return _identifier_name(table_node.this, context)


def _extract_reference(
    reference: exp.Reference,
    *,
    source_table: str,
    source_columns: tuple[str, ...],
) -> ForeignKeySchema:
    target = reference.args.get("this")
    if not isinstance(target, exp.Schema):
        raise SchemaParseError(
            f"foreign key in table '{source_table}' must declare target columns"
        )

    target_table = _table_name(target.this, "foreign key target")
    target_columns = tuple(
        _identifier_name(column, "foreign key target column")
        for column in target.expressions
    )
    if not source_columns or not target_columns:
        raise SchemaParseError(
            f"foreign key in table '{source_table}' must declare source and target columns"
        )
    if len(source_columns) != len(target_columns):
        raise SchemaParseError(
            f"foreign key in table '{source_table}' has different source and target column counts"
        )

    return ForeignKeySchema(
        source_table=source_table,
        source_columns=source_columns,
        target_table=target_table,
        target_columns=target_columns,
    )


def _parse_ddl_schema(schema_text: str) -> DatabaseSchema:
    try:
        statements = [statement for statement in parse(schema_text) if statement is not None]
    except SqlglotError:
        raise SchemaParseError(
            "schema DDL could not be parsed; provide complete CREATE TABLE statements"
        ) from None

    if not statements:
        raise SchemaParseError("schema must contain at least one CREATE TABLE statement")

    tables: list[TableSchema] = []
    foreign_keys: list[ForeignKeySchema] = []
    for statement in statements:
        if not isinstance(statement, exp.Create) or str(
            statement.args.get("kind", "")
        ).upper().split(".")[-1] != "TABLE":
            raise SchemaParseError("schema DDL may contain only CREATE TABLE statements")

        definition = statement.this
        if not isinstance(definition, exp.Schema):
            raise SchemaParseError(
                "CREATE TABLE statements must list their columns explicitly"
            )

        table_name = _table_name(definition.this, "CREATE TABLE name")
        columns: list[ColumnSchema] = []
        table_foreign_keys: list[ForeignKeySchema] = []
        for item in definition.expressions:
            if isinstance(item, exp.ColumnDef):
                column_name = _identifier_name(item.this, f"column in table '{table_name}'")
                data_type_node = item.args.get("kind")
                data_type = data_type_node.sql() if data_type_node is not None else None
                columns.append(ColumnSchema(name=column_name, data_type=data_type))

                for constraint in item.args.get("constraints") or ():
                    kind = constraint.args.get("kind")
                    if isinstance(kind, exp.Reference):
                        table_foreign_keys.append(
                            _extract_reference(
                                kind,
                                source_table=table_name,
                                source_columns=(column_name,),
                            )
                        )
                continue

            foreign_key_nodes: list[exp.ForeignKey] = []
            if isinstance(item, exp.ForeignKey):
                foreign_key_nodes.append(item)
            elif isinstance(item, exp.Constraint):
                foreign_key_nodes.extend(item.find_all(exp.ForeignKey))

            for foreign_key in foreign_key_nodes:
                source_columns = tuple(
                    _identifier_name(column, f"foreign key in table '{table_name}'")
                    for column in foreign_key.expressions
                )
                reference = foreign_key.args.get("reference")
                if not isinstance(reference, exp.Reference):
                    raise SchemaParseError(
                        f"foreign key in table '{table_name}' must declare REFERENCES"
                    )
                table_foreign_keys.append(
                    _extract_reference(
                        reference,
                        source_table=table_name,
                        source_columns=source_columns,
                    )
                )

        if not columns:
            raise SchemaParseError(f"table '{table_name}' must declare at least one column")
        _validate_unique_columns(table_name, columns)
        tables.append(TableSchema(name=table_name, columns=tuple(columns)))
        foreign_keys.extend(table_foreign_keys)

    _validate_unique_tables(tables)
    _validate_foreign_keys(tables, foreign_keys)
    return DatabaseSchema(
        tables=tuple(tables),
        foreign_keys=tuple(dict.fromkeys(foreign_keys)),
    )


def _validate_unique_columns(table_name: str, columns: list[ColumnSchema]) -> None:
    seen: set[str] = set()
    for column in columns:
        normalized = column.name.casefold()
        if normalized in seen:
            raise SchemaParseError(
                f"duplicate column name '{column.name}' in table '{table_name}'"
            )
        seen.add(normalized)


def _validate_unique_tables(tables: list[TableSchema]) -> None:
    seen: set[str] = set()
    for table in tables:
        normalized = table.name.casefold()
        if normalized in seen:
            raise SchemaParseError(f"duplicate table name '{table.name}'")
        seen.add(normalized)


def _validate_foreign_keys(
    tables: list[TableSchema], foreign_keys: list[ForeignKeySchema]
) -> None:
    table_by_name = {table.name.casefold(): table for table in tables}
    for foreign_key in foreign_keys:
        source = table_by_name.get(foreign_key.source_table.casefold())
        target = table_by_name.get(foreign_key.target_table.casefold())
        if source is None:
            raise SchemaParseError(
                f"foreign key source table '{foreign_key.source_table}' is not declared"
            )
        if target is None:
            raise SchemaParseError(
                f"foreign key target table '{foreign_key.target_table}' is not declared"
            )

        source_columns = {column.name.casefold() for column in source.columns}
        target_columns = {column.name.casefold() for column in target.columns}
        missing_source = [
            name for name in foreign_key.source_columns if name.casefold() not in source_columns
        ]
        missing_target = [
            name for name in foreign_key.target_columns if name.casefold() not in target_columns
        ]
        if missing_source:
            raise SchemaParseError(
                f"foreign key in table '{source.name}' references undeclared source column(s): "
                + ", ".join(missing_source)
            )
        if missing_target:
            raise SchemaParseError(
                f"foreign key in table '{source.name}' references undeclared target column(s) "
                f"in table '{target.name}': " + ", ".join(missing_target)
            )


def _parse_simple_schema(schema_text: str) -> DatabaseSchema:
    tables: list[TableSchema] = []

    for line_number, line in enumerate(schema_text.splitlines(), start=1):
        if not line.strip():
            continue

        match = _TABLE_DECLARATION.fullmatch(line)
        if match is None:
            raise SchemaParseError(
                f"line {line_number}: expected 'Table name(column, column)'"
            )

        table_name, column_text = match.groups()
        columns: list[ColumnSchema] = []
        for declaration in _split_column_declarations(column_text, line_number):
            declaration = declaration.strip()
            if not declaration:
                raise SchemaParseError(
                    f"line {line_number}: table '{table_name}' has an empty column entry"
                )

            if ":" in declaration:
                column_name, data_type = declaration.split(":", maxsplit=1)
                column_name = column_name.strip()
                data_type = data_type.strip()
                if not data_type:
                    raise SchemaParseError(
                        f"line {line_number}: column '{column_name}' has an empty data type"
                    )
            else:
                column_name = declaration
                data_type = None

            if not _IDENTIFIER.fullmatch(column_name):
                raise SchemaParseError(
                    f"line {line_number}: invalid column name '{column_name}'"
                )
            columns.append(ColumnSchema(name=column_name, data_type=data_type))

        if not columns:
            raise SchemaParseError(
                f"line {line_number}: table '{table_name}' must declare at least one column"
            )
        _validate_unique_columns(table_name, columns)
        tables.append(TableSchema(name=table_name, columns=tuple(columns)))

    if not tables:
        raise SchemaParseError("schema must contain at least one table declaration")
    _validate_unique_tables(tables)
    return DatabaseSchema(tables=tuple(tables))


def parse_schema(schema_text: str) -> DatabaseSchema:
    """Parse simple declarations or generic-dialect CREATE TABLE DDL.

    CREATE TABLE parsing extracts columns, normalized SQLGlot data types, and
    explicitly declared inline or table-level foreign keys. It does not guess
    relationships from column names.
    """
    if not isinstance(schema_text, str):
        raise SchemaParseError("schema must be provided as text")
    if not schema_text.strip():
        raise SchemaParseError("schema must contain at least one table declaration")

    if _CREATE_TABLE.search(schema_text):
        return _parse_ddl_schema(schema_text)
    return _parse_simple_schema(schema_text)

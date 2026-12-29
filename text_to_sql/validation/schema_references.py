"""Validate SQL table and column references against a supplied schema."""

import re

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from text_to_sql.schema import DatabaseSchema
from text_to_sql.validation.result import SQLValidationError


_UNRESOLVED_COLUMN = re.compile(
    r"Column '([^']+)' could not be resolved(?: for table: '([^']+)')?"
)
_UNKNOWN_COLUMN = re.compile(r"Unknown column: ([A-Za-z_][A-Za-z0-9_]*)")


def _column_failure_message(
    statement: exp.Expression,
    schema: DatabaseSchema,
    error: SqlglotError,
) -> str:
    """Translate SQLGlot's unresolved-column result into a useful safe message."""
    generic = (
        "SQL schema-reference validation failed: a column reference is missing or "
        "ambiguous, or its table alias cannot be resolved against the supplied schema."
    )
    detail = str(error)
    unresolved_match = _UNRESOLVED_COLUMN.search(detail)
    unknown_match = _UNKNOWN_COLUMN.search(detail)
    if unresolved_match is None and unknown_match is None:
        return generic

    column_name = (
        unresolved_match.group(1)
        if unresolved_match is not None
        else unknown_match.group(1)
    )
    unresolved_alias = (
        unresolved_match.group(2)
        if unresolved_match is not None
        else None
    )
    schema_tables = {table.name.casefold(): table for table in schema.tables}
    source_names: list[str] = []
    present_in: list[str] = []
    for scope in traverse_scope(statement):
        matching_columns = [
            column
            for column in scope.columns
            if column.name.casefold() == column_name.casefold()
        ]
        for column in matching_columns:
            if column.table:
                source = next(
                    (
                        value
                        for alias, value in scope.sources.items()
                        if alias.casefold() == column.table.casefold()
                    ),
                    None,
                )
                if source is None:
                    continue
                if isinstance(source, exp.Table):
                    table_name = source.name
                    source_names.append(table_name)
                    table = schema_tables.get(table_name.casefold())
                    if table and any(
                        item.name.casefold() == column_name.casefold()
                        for item in table.columns
                    ):
                        present_in.append(table_name)
                elif isinstance(source, Scope):
                    source_names.append(column.table)
                continue

            for alias, source in scope.sources.items():
                if isinstance(source, exp.Table):
                    table_name = source.name
                    source_names.append(table_name)
                    table = schema_tables.get(table_name.casefold())
                    if table and any(
                        item.name.casefold() == column_name.casefold()
                        for item in table.columns
                    ):
                        present_in.append(table_name)
                elif isinstance(source, Scope):
                    source_names.append(alias)

        if source_names:
            break

    source_names = list(dict.fromkeys(source_names))
    present_in = list(dict.fromkeys(present_in))
    quoted_column = repr(column_name)

    if unresolved_alias:
        return (
            "SQL schema-reference validation failed: column reference "
            f"{quoted_column} uses unresolved table alias {unresolved_alias!r}."
        )
    if len(present_in) > 1:
        tables = ", ".join(repr(name) for name in present_in)
        return (
            "SQL schema-reference validation failed: column reference "
            f"{quoted_column} is ambiguous across tables {tables}."
        )
    if len(present_in) == 1:
        return (
            "SQL schema-reference validation failed: column reference "
            f"{quoted_column} could not be resolved in table {present_in[0]!r}."
        )
    if len(source_names) == 1:
        return (
            "SQL schema-reference validation failed: column reference "
            f"{quoted_column} is not declared in table {source_names[0]!r}."
        )
    if source_names:
        tables = ", ".join(repr(name) for name in source_names)
        return (
            "SQL schema-reference validation failed: column reference "
            f"{quoted_column} is not declared in the relevant table(s) {tables}."
        )
    return (
        "SQL schema-reference validation failed: column reference "
        f"{quoted_column} is missing or cannot be resolved in the supplied schema."
    )


def validate_schema_references(
    statement: exp.Expression,
    schema: DatabaseSchema,
) -> None:
    """Reject physical table and column references not resolved by the schema.

    SQLGlot scope traversal distinguishes physical tables from CTE and
    subquery sources. Its qualifier then resolves aliases, qualified and
    unqualified columns, and correlated references using the supplied columns.
    """
    schema_tables = {table.name.casefold(): table for table in schema.tables}

    for scope in traverse_scope(statement):
        for source in scope.sources.values():
            if isinstance(source, Scope):
                # A CTE or derived subquery. Its underlying sources are visited
                # separately by traverse_scope.
                continue
            if not isinstance(source, exp.Table):
                raise SQLValidationError(
                    "SQL schema-reference validation failed: a table-valued source cannot be checked against the supplied schema."
                )

            if source.args.get("db") is not None or source.args.get("catalog") is not None:
                raise SQLValidationError(
                    "SQL schema-reference validation failed: qualified database or catalog names are not present in the supplied schema."
                )

            table_name = source.name
            if table_name.casefold() not in schema_tables:
                raise SQLValidationError(
                    f"SQL schema-reference validation failed: table '{table_name}' is not present in the supplied schema."
                )

    sqlglot_schema = {
        table.name: {column.name: column.data_type for column in table.columns}
        for table in schema.tables
    }

    try:
        # Expanding stars lets SQLGlot check references such as q.missing when
        # q is a CTE or subquery that selected * from a known table.
        qualify(
            statement.copy(),
            schema=sqlglot_schema,
            validate_qualify_columns=True,
            quote_identifiers=False,
            identify=False,
            expand_stars=True,
        )
    except SqlglotError as error:
        raise SQLValidationError(
            _column_failure_message(statement, schema, error)
        ) from error

"""Validate JOIN conditions against explicitly declared schema relationships."""

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from text_to_sql.schema import DatabaseSchema, ForeignKeySchema
from text_to_sql.validation.result import SQLValidationError


def _source(scope: Scope, alias: str) -> exp.Table | Scope | None:
    normalized_alias = alias.casefold()
    for source_alias, source in scope.sources.items():
        if source_alias.casefold() == normalized_alias:
            return source
    return None


def _physical_table(scope: Scope, alias: str) -> str | None:
    source = _source(scope, alias)
    if isinstance(source, exp.Table):
        return source.name
    return None


def _join_equality_pairs(join: exp.Join) -> set[tuple[str, str, str, str]]:
    condition = join.args.get("on")
    pairs: set[tuple[str, str, str, str]] = set()
    if condition is None:
        return pairs

    for equality in condition.find_all(exp.EQ):
        left = equality.this
        right = equality.expression
        if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
            continue
        if not left.table or not right.table:
            continue
        pair = (
            left.table.casefold(),
            left.name.casefold(),
            right.table.casefold(),
            right.name.casefold(),
        )
        pairs.add(pair)
        pairs.add((pair[2], pair[3], pair[0], pair[1]))
    return pairs


def _relationship_matches_join(
    foreign_key: ForeignKeySchema,
    left_table: str,
    left_alias: str,
    right_table: str,
    right_alias: str,
    equality_pairs: set[tuple[str, str, str, str]],
    using_columns: set[str],
) -> bool:
    source_table = foreign_key.source_table.casefold()
    target_table = foreign_key.target_table.casefold()
    relationship_options: list[tuple[set[tuple[str, str, str, str]], set[str]]] = []
    if (
        left_table.casefold() == source_table
        and right_table.casefold() == target_table
    ):
        relationship_options.append(
            (
                {
                    (
                        left_alias.casefold(),
                        source_column.casefold(),
                        right_alias.casefold(),
                        target_column.casefold(),
                    )
                    for source_column, target_column in zip(
                        foreign_key.source_columns, foreign_key.target_columns
                    )
                },
                {
                    source_column.casefold()
                    for source_column, target_column in zip(
                        foreign_key.source_columns, foreign_key.target_columns
                    )
                    if source_column.casefold() == target_column.casefold()
                },
            )
        )
    if (
        left_table.casefold() == target_table
        and right_table.casefold() == source_table
    ):
        relationship_options.append(
            (
                {
                    (
                        left_alias.casefold(),
                        target_column.casefold(),
                        right_alias.casefold(),
                        source_column.casefold(),
                    )
                    for source_column, target_column in zip(
                        foreign_key.source_columns, foreign_key.target_columns
                    )
                },
                {
                    target_column.casefold()
                    for source_column, target_column in zip(
                        foreign_key.source_columns, foreign_key.target_columns
                    )
                    if source_column.casefold() == target_column.casefold()
                },
            )
        )
    if not relationship_options:
        return False

    for expected_pairs, expected_using in relationship_options:
        if using_columns:
            if expected_using and expected_using.issubset(using_columns):
                return True
        elif expected_pairs and expected_pairs.issubset(equality_pairs):
            return True
    return False


def _join_failure(left_table: str, right_table: str) -> SQLValidationError:
    return SQLValidationError(
        "SQL relationship validation failed: JOIN between "
        f"'{left_table}' and '{right_table}' has no matching declared foreign key. "
        "Provide the relationship in the schema or clarify the request."
    )


def validate_join_relationships(
    statement: exp.Expression,
    schema: DatabaseSchema,
) -> None:
    """Reject non-cross joins that do not match an explicit foreign key.

    The check is intentionally conservative. It supports direct physical table
    sources, aliases, equality conditions, and `USING` when the FK uses the same
    column names. Joins through CTEs or derived tables fail closed because the
    current schema contract has no column-lineage relationship metadata.
    """
    for scope in traverse_scope(statement):
        from_clause = scope.expression.args.get("from_") or scope.expression.args.get("from")
        if from_clause is None:
            continue

        base_sources = [from_clause.this, *(from_clause.expressions or [])]
        if len(base_sources) > 1:
            raise SQLValidationError(
                "SQL relationship validation failed: comma-separated table sources "
                "are not allowed. Use a declared foreign-key JOIN or an explicit CROSS JOIN."
            )
        left_aliases = [source.alias_or_name for source in base_sources]

        for join in scope.expression.args.get("joins") or ():
            join_kind = str(join.args.get("kind") or "").upper()
            if join_kind == "CROSS":
                left_aliases.append(join.this.alias_or_name)
                continue

            right_alias = join.this.alias_or_name
            right_table = _physical_table(scope, right_alias)
            equality_pairs = _join_equality_pairs(join)
            using_columns = {
                identifier.name.casefold()
                for identifier in join.args.get("using") or ()
                if isinstance(identifier, exp.Identifier)
            }

            matched = False
            left_table_names: list[str] = []
            for left_alias in left_aliases:
                left_table = _physical_table(scope, left_alias)
                if left_table is None:
                    continue
                left_table_names.append(left_table)
                if right_table is None:
                    continue
                if any(
                    _relationship_matches_join(
                        foreign_key,
                        left_table,
                        left_alias,
                        right_table,
                        right_alias,
                        equality_pairs,
                        using_columns,
                    )
                    for foreign_key in schema.foreign_keys
                ):
                    matched = True
                    break

            if not matched:
                left_label = left_table_names[-1] if left_table_names else "supplied tables"
                right_label = right_table or right_alias
                raise _join_failure(left_label, right_label)

            left_aliases.append(right_alias)

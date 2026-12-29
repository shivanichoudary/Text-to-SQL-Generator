"""SQL syntax and read-only statement validation using SQLGlot."""

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType, Tokenizer

from text_to_sql.validation.result import SQLValidationError


def _is_select_query(expression: exp.Expression) -> bool:
    """Return whether a query root is SELECT or a set operation of SELECTs."""
    if isinstance(expression, exp.Select):
        return True
    if isinstance(expression, exp.SetOperation):
        left = expression.args.get("this")
        right = expression.args.get("expression")
        return (
            isinstance(left, exp.Expression)
            and isinstance(right, exp.Expression)
            and _is_select_query(left)
            and _is_select_query(right)
        )
    return False


def validate_sql_syntax(sql_query: str) -> exp.Expression:
    """Parse one read-only SELECT statement and reject unsafe SQL constructs.

    SQLGlot's generic/default dialect is used because the user has not supplied a
    target database dialect. The returned AST is for validation only; it is not
    executed or used to rewrite the SQL returned to the caller.
    """
    try:
        parsed_statements = parse(sql_query)
    except SqlglotError as error:
        raise SQLValidationError(
            "SQL syntax validation failed: the generated SQL could not be parsed."
        ) from error

    statements = [statement for statement in parsed_statements if statement is not None]
    if len(statements) != 1:
        raise SQLValidationError(
            "SQL validation failed: exactly one non-empty SQL statement is required."
        )

    statement = statements[0]
    if not _is_select_query(statement):
        raise SQLValidationError(
            "SQL safety validation failed: only one read-only SELECT query is allowed."
        )

    if any(
        isinstance(node, (exp.DML, exp.DDL, exp.Command))
        for node in statement.walk()
    ):
        raise SQLValidationError(
            "SQL safety validation failed: write operations and commands are not allowed."
        )

    for select in statement.find_all(exp.Select):
        if select.args.get("into") is not None:
            raise SQLValidationError(
                "SQL safety validation failed: SELECT INTO is not allowed."
            )
        if select.args.get("locks"):
            raise SQLValidationError(
                "SQL safety validation failed: row-locking clauses are not allowed."
            )

    joins = list(statement.find_all(exp.Join))
    tokens = Tokenizer().tokenize(sql_query)
    explicit_cross_join_count = sum(
        token.token_type == TokenType.CROSS
        and index + 1 < len(tokens)
        and tokens[index + 1].token_type == TokenType.JOIN
        for index, token in enumerate(tokens)
    )
    parsed_cross_join_count = sum(
        str(join.args.get("kind") or "").upper() == "CROSS" for join in joins
    )
    if explicit_cross_join_count != parsed_cross_join_count:
        raise SQLValidationError(
            "SQL safety validation failed: each JOIN must have an explicit ON or USING condition; use an explicit CROSS JOIN for an unconditional join."
        )

    for join in joins:
        method = str(join.args.get("method") or "").upper()
        kind = str(join.args.get("kind") or "").upper()
        if "NATURAL" in method:
            raise SQLValidationError(
                "SQL safety validation failed: NATURAL JOIN is not allowed."
            )
        if kind == "CROSS":
            continue
        if join.args.get("on") is None and not join.args.get("using"):
            raise SQLValidationError(
                "SQL safety validation failed: each JOIN must have an explicit ON or USING condition; CROSS JOIN is allowed."
            )

    return statement

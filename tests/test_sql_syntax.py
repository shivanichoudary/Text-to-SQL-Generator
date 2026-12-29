"""Offline tests for SQL syntax and read-only statement validation."""

import unittest

from sqlglot import exp

from text_to_sql.validation.result import SQLValidationError
from text_to_sql.validation.sql_syntax import validate_sql_syntax


class ValidateSQLSyntaxTests(unittest.TestCase):
    def test_accepts_select_cte_subquery_and_set_operations(self) -> None:
        statements = (
            "SELECT id FROM users",
            "WITH recent AS (SELECT id FROM users) SELECT id FROM recent",
            "SELECT id FROM (SELECT id FROM users) q",
            "SELECT id FROM users UNION SELECT id FROM archived_users",
            "SELECT id FROM users;;;",
        )

        for sql_query in statements:
            with self.subTest(sql_query=sql_query):
                result = validate_sql_syntax(sql_query)
                self.assertIsInstance(result, exp.Expression)

    def test_rejects_invalid_sql_syntax(self) -> None:
        with self.assertRaisesRegex(SQLValidationError, "could not be parsed"):
            validate_sql_syntax("SELECT * FROM")

    def test_requires_exactly_one_non_empty_statement(self) -> None:
        for sql_query in (
            "",
            "; ;",
            "SELECT id FROM users; SELECT id FROM users",
            "SELECT id FROM users; DELETE FROM users",
        ):
            with self.subTest(sql_query=sql_query):
                with self.assertRaisesRegex(SQLValidationError, "exactly one"):
                    validate_sql_syntax(sql_query)

    def test_rejects_non_select_statements_and_commands(self) -> None:
        statements = (
            "INSERT INTO users (id) VALUES (1)",
            "UPDATE users SET id = 1",
            "DELETE FROM users",
            "DROP TABLE users",
            "ALTER TABLE users ADD COLUMN email TEXT",
            "CREATE TABLE users (id INT)",
            "VACUUM",
        )

        for sql_query in statements:
            with self.subTest(sql_query=sql_query):
                with self.assertRaisesRegex(SQLValidationError, "only one read-only SELECT"):
                    validate_sql_syntax(sql_query)

    def test_rejects_write_operation_inside_select_cte(self) -> None:
        sql_query = "WITH changed AS (DELETE FROM users RETURNING id) SELECT id FROM changed"

        with self.assertRaisesRegex(SQLValidationError, "write operations"):
            validate_sql_syntax(sql_query)

    def test_rejects_select_into_and_row_locks(self) -> None:
        for sql_query, message in (
            ("SELECT id INTO archive FROM users", "SELECT INTO"),
            ("SELECT id FROM users FOR UPDATE", "row-locking"),
        ):
            with self.subTest(sql_query=sql_query):
                with self.assertRaisesRegex(SQLValidationError, message):
                    validate_sql_syntax(sql_query)

    def test_rejects_natural_join_and_join_without_condition(self) -> None:
        statements = (
            ("SELECT * FROM users NATURAL JOIN orders", "NATURAL JOIN"),
            ("SELECT * FROM users JOIN orders", "explicit ON or USING"),
            ("SELECT * FROM users, orders", "explicit ON or USING"),
        )

        for sql_query, message in statements:
            with self.subTest(sql_query=sql_query):
                with self.assertRaisesRegex(SQLValidationError, message):
                    validate_sql_syntax(sql_query)

    def test_allows_explicit_condition_and_cross_joins(self) -> None:
        statements = (
            "SELECT u.id FROM users u JOIN orders o ON u.id = o.user_id",
            "SELECT u.id FROM users u JOIN orders o USING (id)",
            "SELECT u.id FROM users u CROSS JOIN orders o",
        )

        for sql_query in statements:
            with self.subTest(sql_query=sql_query):
                validate_sql_syntax(sql_query)


if __name__ == "__main__":
    unittest.main()

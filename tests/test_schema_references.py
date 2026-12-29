"""Offline tests for schema-reference qualification behavior."""

import unittest

from text_to_sql.schema import DatabaseSchema, parse_schema
from text_to_sql.validation.result import SQLValidationError
from text_to_sql.validation.schema_references import validate_schema_references
from text_to_sql.validation.sql_syntax import validate_sql_syntax


class ValidateSchemaReferencesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema: DatabaseSchema = parse_schema(
            "Table users(id, name, manager_id)\n"
            "Table orders(id, user_id, total)"
        )

    def assert_valid_references(self, sql_query: str) -> None:
        statement = validate_sql_syntax(sql_query)
        validate_schema_references(statement, self.schema)

    def assert_invalid_references(self, sql_query: str) -> None:
        statement = validate_sql_syntax(sql_query)
        with self.assertRaises(SQLValidationError):
            validate_schema_references(statement, self.schema)

    def test_accepts_case_variations_and_unqualified_columns(self) -> None:
        self.assert_valid_references("SELECT ID, name FROM USERS")

    def test_validates_each_set_operation_branch(self) -> None:
        self.assert_valid_references(
            "SELECT id FROM users UNION SELECT id FROM orders"
        )
        self.assert_invalid_references(
            "SELECT id FROM users UNION SELECT email FROM orders"
        )

    def test_accepts_aliases_and_qualified_columns(self) -> None:
        self.assert_valid_references("SELECT u.id FROM users AS u WHERE u.name = 'A'")

    def test_rejects_nonexistent_physical_table_even_without_column_references(self) -> None:
        self.assert_invalid_references("SELECT 1 FROM customers")

    def test_rejects_nonexistent_column(self) -> None:
        self.assert_invalid_references("SELECT u.email FROM users u")

    def test_rejects_unknown_table_alias(self) -> None:
        self.assert_invalid_references("SELECT x.id FROM users u")

    def test_rejects_base_table_name_after_alias_is_assigned(self) -> None:
        self.assert_invalid_references("SELECT users.id FROM users u")

    def test_rejects_ambiguous_unqualified_join_column(self) -> None:
        self.assert_invalid_references(
            "SELECT id FROM users u JOIN orders o ON u.id = o.id"
        )

    def test_accepts_self_join_with_distinct_aliases(self) -> None:
        self.assert_valid_references(
            "SELECT employee.id FROM users employee "
            "JOIN users manager ON employee.manager_id = manager.id"
        )

    def test_accepts_join_and_using_when_references_exist(self) -> None:
        self.assert_valid_references(
            "SELECT u.id FROM users u JOIN orders o ON u.id = o.user_id"
        )

        schema_with_shared_id = parse_schema(
            "Table users(id, name)\nTable orders(id, user_id)"
        )
        statement = validate_sql_syntax(
            "SELECT u.id FROM users u JOIN orders o USING (id)"
        )
        validate_schema_references(statement, schema_with_shared_id)

    def test_rejects_unknown_using_column(self) -> None:
        statement = validate_sql_syntax(
            "SELECT u.id FROM users u JOIN orders o USING (missing)"
        )
        with self.assertRaisesRegex(SQLValidationError, "column reference"):
            validate_schema_references(statement, self.schema)

    def test_accepts_ctes_and_validates_their_projected_columns(self) -> None:
        self.assert_valid_references(
            "WITH named_users AS (SELECT id, name FROM users) "
            "SELECT named_users.id FROM named_users"
        )
        self.assert_invalid_references(
            "WITH named_users AS (SELECT id FROM users) "
            "SELECT named_users.email FROM named_users"
        )

    def test_accepts_subqueries_and_expands_stars_to_check_columns(self) -> None:
        self.assert_valid_references(
            "SELECT q.id FROM (SELECT * FROM users) q"
        )
        self.assert_invalid_references(
            "SELECT q.email FROM (SELECT * FROM users) q"
        )

    def test_accepts_correlated_outer_reference_and_rejects_missing_outer_column(
        self,
    ) -> None:
        self.assert_valid_references(
            "SELECT u.id FROM users u WHERE EXISTS ("
            "SELECT 1 FROM orders o WHERE o.user_id = u.id)"
        )
        self.assert_invalid_references(
            "SELECT u.id FROM users u WHERE EXISTS ("
            "SELECT 1 FROM orders o WHERE o.user_id = u.email)"
        )

    def test_rejects_database_qualified_table_without_schema_context(self) -> None:
        self.assert_invalid_references("SELECT u.id FROM public.users u")


if __name__ == "__main__":
    unittest.main()

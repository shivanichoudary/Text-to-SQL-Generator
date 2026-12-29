"""Tests for validation against explicitly declared foreign-key relationships."""

import unittest

from text_to_sql.schema import parse_schema
from text_to_sql.validation.relationships import validate_join_relationships
from text_to_sql.validation.result import SQLValidationError
from text_to_sql.validation.sql_syntax import validate_sql_syntax


class JoinRelationshipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = parse_schema(
            "CREATE TABLE users (id INTEGER, department_id INTEGER, "
            "FOREIGN KEY (department_id) REFERENCES departments(id)); "
            "CREATE TABLE departments (id INTEGER, department_name TEXT);"
        )

    def assert_relationship_valid(self, sql: str) -> None:
        validate_join_relationships(validate_sql_syntax(sql), self.schema)

    def assert_relationship_invalid(self, sql: str) -> None:
        with self.assertRaises(SQLValidationError):
            validate_join_relationships(validate_sql_syntax(sql), self.schema)

    def test_accepts_explicit_foreign_key_with_table_aliases(self) -> None:
        self.assert_relationship_valid(
            "SELECT u.id, d.department_name FROM users u "
            "JOIN departments d ON u.department_id = d.id"
        )

    def test_accepts_explicit_foreign_key_in_reversed_order(self) -> None:
        self.assert_relationship_valid(
            "SELECT u.id FROM departments d JOIN users u ON d.id = u.department_id"
        )

    def test_accepts_self_join_when_explicit_self_foreign_key_is_reversed(self) -> None:
        schema = parse_schema(
            "CREATE TABLE employees (id INTEGER, manager_id INTEGER, "
            "FOREIGN KEY (manager_id) REFERENCES employees(id));"
        )
        statement = validate_sql_syntax(
            "SELECT employee.id FROM employees employee "
            "JOIN employees manager ON manager.id = employee.manager_id"
        )

        validate_join_relationships(statement, schema)

    def test_accepts_using_when_declared_foreign_key_columns_share_a_name(self) -> None:
        schema = parse_schema(
            "CREATE TABLE orders (id INTEGER, user_id INTEGER, "
            "FOREIGN KEY (user_id) REFERENCES users(user_id)); "
            "CREATE TABLE users (user_id INTEGER, name TEXT);"
        )
        statement = validate_sql_syntax(
            "SELECT o.id FROM orders o JOIN users u USING (user_id)"
        )

        validate_join_relationships(statement, schema)

    def test_rejects_join_when_column_names_match_but_fk_is_not_declared(self) -> None:
        schema = parse_schema(
            "CREATE TABLE users (id INTEGER, department_id INTEGER); "
            "CREATE TABLE departments (id INTEGER, department_name TEXT);"
        )
        statement = validate_sql_syntax(
            "SELECT u.id FROM users u JOIN departments d "
            "ON u.department_id = d.id"
        )

        with self.assertRaisesRegex(SQLValidationError, "no matching declared foreign key"):
            validate_join_relationships(statement, schema)

    def test_rejects_join_with_unrelated_explicit_on_condition(self) -> None:
        self.assert_relationship_invalid(
            "SELECT u.id FROM users u JOIN departments d ON u.id = d.id"
        )

    def test_rejects_incomplete_composite_foreign_key_condition(self) -> None:
        schema = parse_schema(
            "CREATE TABLE memberships (user_id INTEGER, group_id INTEGER, "
            "FOREIGN KEY (user_id, group_id) "
            "REFERENCES group_members(user_id, group_id)); "
            "CREATE TABLE group_members (user_id INTEGER, group_id INTEGER);"
        )
        statement = validate_sql_syntax(
            "SELECT m.user_id FROM memberships m JOIN group_members g "
            "ON m.user_id = g.user_id"
        )

        with self.assertRaises(SQLValidationError):
            validate_join_relationships(statement, schema)

    def test_accepts_composite_foreign_key_when_all_pairs_are_present(self) -> None:
        schema = parse_schema(
            "CREATE TABLE memberships (user_id INTEGER, group_id INTEGER, "
            "FOREIGN KEY (user_id, group_id) "
            "REFERENCES group_members(user_id, group_id)); "
            "CREATE TABLE group_members (user_id INTEGER, group_id INTEGER);"
        )
        statement = validate_sql_syntax(
            "SELECT m.user_id FROM memberships m JOIN group_members g "
            "ON m.user_id = g.user_id AND m.group_id = g.group_id"
        )

        validate_join_relationships(statement, schema)

    def test_allows_explicit_cross_join_without_foreign_key(self) -> None:
        schema = parse_schema(
            "CREATE TABLE users (id INTEGER); CREATE TABLE labels (name TEXT);"
        )
        statement = validate_sql_syntax("SELECT users.id FROM users CROSS JOIN labels")

        validate_join_relationships(statement, schema)

    def test_rejects_implicit_comma_join(self) -> None:
        with self.assertRaisesRegex(SQLValidationError, "explicit ON or USING"):
            validate_sql_syntax("SELECT users.id FROM users, labels")

    def test_rejects_join_through_cte_when_relationship_cannot_be_proven(self) -> None:
        statement = validate_sql_syntax(
            "WITH u AS (SELECT id, department_id FROM users) "
            "SELECT u.id FROM u JOIN departments d ON u.department_id = d.id"
        )

        with self.assertRaisesRegex(SQLValidationError, "no matching declared foreign key"):
            validate_join_relationships(statement, self.schema)


if __name__ == "__main__":
    unittest.main()

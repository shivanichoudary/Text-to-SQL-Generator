"""Unit tests for parsing user-provided schema text."""

import unittest

from text_to_sql.schema import (
    ColumnSchema,
    DatabaseSchema,
    ForeignKeySchema,
    SchemaParseError,
    TableSchema,
    parse_schema,
)


class ParseSchemaTests(unittest.TestCase):
    def test_parses_a_single_table_without_data_types(self) -> None:
        result = parse_schema("Table users(id, name, age)")

        self.assertEqual(
            result,
            DatabaseSchema(
                tables=(
                    TableSchema(
                        name="users",
                        columns=(
                            ColumnSchema(name="id"),
                            ColumnSchema(name="name"),
                            ColumnSchema(name="age"),
                        ),
                    ),
                )
            ),
        )

    def test_parses_multiple_tables_with_whitespace_and_keyword_case_variations(
        self,
    ) -> None:
        result = parse_schema(
            "  tAbLe users ( id , name )  \n\n TABLE Orders ( order_id , user_id ) "
        )

        self.assertEqual(
            result,
            DatabaseSchema(
                tables=(
                    TableSchema(
                        name="users",
                        columns=(ColumnSchema(name="id"), ColumnSchema(name="name")),
                    ),
                    TableSchema(
                        name="Orders",
                        columns=(
                            ColumnSchema(name="order_id"),
                            ColumnSchema(name="user_id"),
                        ),
                    ),
                )
            ),
        )

    def test_preserves_explicit_data_types_and_parameter_commas(self) -> None:
        result = parse_schema(
            "Table accounts(id: INTEGER, balance: DECIMAL(10, 2))"
        )

        self.assertEqual(
            result.tables[0].columns,
            (
                ColumnSchema(name="id", data_type="INTEGER"),
                ColumnSchema(name="balance", data_type="DECIMAL(10, 2)"),
            ),
        )

    def test_rejects_empty_schema(self) -> None:
        for schema_text in ("", "   ", "\n \t\n"):
            with self.subTest(schema_text=repr(schema_text)):
                with self.assertRaisesRegex(SchemaParseError, "at least one table"):
                    parse_schema(schema_text)

    def test_rejects_non_string_schema(self) -> None:
        with self.assertRaisesRegex(SchemaParseError, "provided as text"):
            parse_schema(None)  # type: ignore[arg-type]

    def test_rejects_malformed_table_declarations(self) -> None:
        malformed_schemas = (
            "users(id, name)",
            "Table (id, name)",
            "Table users id, name",
            "Table users(id, name",
            "Table users(balance: DECIMAL(10, 2)",
            "Table users(balance: DECIMAL(10, 2)))",
            "Table users()",
            "Table users(id,,name)",
            "Table users(id, name,)",
            "Table users(id:)",
            "Table users(first name)",
        )

        for schema_text in malformed_schemas:
            with self.subTest(schema_text=schema_text):
                with self.assertRaises(SchemaParseError):
                    parse_schema(schema_text)

    def test_rejects_duplicate_table_names_case_insensitively(self) -> None:
        schema_text = "Table users(id)\nTABLE USERS(name)"

        with self.assertRaisesRegex(SchemaParseError, "duplicate table name"):
            parse_schema(schema_text)

    def test_rejects_duplicate_column_names_within_a_table(self) -> None:
        schema_text = "Table users(id, name, NAME)"

        with self.assertRaisesRegex(SchemaParseError, "duplicate column name"):
            parse_schema(schema_text)

    def test_allows_same_column_name_in_different_tables(self) -> None:
        result = parse_schema("Table users(id)\nTable orders(id)")

        self.assertEqual(len(result.tables), 2)
        self.assertEqual(result.tables[0].columns[0].name, "id")
        self.assertEqual(result.tables[1].columns[0].name, "id")

    def test_parses_multiple_create_table_statements_and_inline_foreign_key(self) -> None:
        result = parse_schema(
            """CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name VARCHAR(100),
                department_id INTEGER REFERENCES departments(id)
            );
            CREATE TABLE departments (
                id INTEGER PRIMARY KEY,
                department_name VARCHAR(100)
            );"""
        )

        self.assertEqual([table.name for table in result.tables], ["users", "departments"])
        self.assertEqual(
            result.tables[0].columns,
            (
                ColumnSchema(name="id", data_type="INT"),
                ColumnSchema(name="name", data_type="VARCHAR(100)"),
                ColumnSchema(name="department_id", data_type="INT"),
            ),
        )
        self.assertEqual(
            result.foreign_keys,
            (
                ForeignKeySchema(
                    source_table="users",
                    source_columns=("department_id",),
                    target_table="departments",
                    target_columns=("id",),
                ),
            ),
        )

    def test_parses_table_level_composite_foreign_key(self) -> None:
        result = parse_schema(
            """CREATE TABLE memberships (
                user_id INTEGER,
                group_id INTEGER,
                CONSTRAINT fk_membership FOREIGN KEY (user_id, group_id)
                    REFERENCES group_members(user_id, group_id)
            );
            CREATE TABLE group_members (user_id INTEGER, group_id INTEGER);"""
        )

        self.assertEqual(
            result.foreign_keys,
            (
                ForeignKeySchema(
                    source_table="memberships",
                    source_columns=("user_id", "group_id"),
                    target_table="group_members",
                    target_columns=("user_id", "group_id"),
                ),
            ),
        )

    def test_rejects_foreign_key_to_missing_table_or_column(self) -> None:
        malformed = (
            "CREATE TABLE users (department_id INTEGER REFERENCES departments(id));",
            "CREATE TABLE users (department_id INTEGER REFERENCES departments(missing)); "
            "CREATE TABLE departments (id INTEGER);",
        )

        for schema_text in malformed:
            with self.subTest(schema_text=schema_text):
                with self.assertRaisesRegex(SchemaParseError, "foreign key"):
                    parse_schema(schema_text)

    def test_rejects_duplicate_tables_and_columns_in_create_table_ddl(self) -> None:
        schemas = (
            "CREATE TABLE users (id INTEGER, ID TEXT);",
            "CREATE TABLE users (id INTEGER); CREATE TABLE USERS (name TEXT);",
        )

        for schema_text in schemas:
            with self.subTest(schema_text=schema_text):
                with self.assertRaises(SchemaParseError):
                    parse_schema(schema_text)

    def test_rejects_non_table_statements_mixed_into_ddl(self) -> None:
        with self.assertRaisesRegex(SchemaParseError, "only CREATE TABLE"):
            parse_schema("CREATE TABLE users (id INTEGER); DROP TABLE users;")


if __name__ == "__main__":
    unittest.main()

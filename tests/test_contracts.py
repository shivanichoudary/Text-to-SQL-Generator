"""Unit tests for the required Text-to-SQL response contract."""

import unittest

from pydantic import ValidationError

from text_to_sql.contracts import SQLResponse


class SQLResponseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.valid_response = {
            "sql_query": "SELECT * FROM users WHERE age > 25;",
            "explanation": "This query returns users older than 25.",
            "tables_used": ["users"],
            "conditions_applied": ["age > 25"],
        }

    def test_accepts_valid_response_and_keeps_exact_fields(self) -> None:
        response = SQLResponse.model_validate(self.valid_response)

        self.assertEqual(
            list(response.model_dump()),
            ["sql_query", "explanation", "tables_used", "conditions_applied"],
        )
        self.assertEqual(response.model_dump(), self.valid_response)

    def test_accepts_safe_failure_response(self) -> None:
        safe_failure = {
            "sql_query": "",
            "explanation": "The requested age column is missing from the schema.",
            "tables_used": [],
            "conditions_applied": [],
        }

        response = SQLResponse.model_validate(safe_failure)

        self.assertEqual(response.model_dump(), safe_failure)

    def test_requires_every_field(self) -> None:
        for field_name in self.valid_response:
            with self.subTest(missing_field=field_name):
                incomplete_response = {
                    key: value
                    for key, value in self.valid_response.items()
                    if key != field_name
                }
                with self.assertRaises(ValidationError):
                    SQLResponse.model_validate(incomplete_response)

    def test_rejects_wrong_scalar_types(self) -> None:
        invalid_values = {
            "sql_query": 123,
            "explanation": None,
            "tables_used": "users",
            "conditions_applied": "age > 25",
        }

        for field_name, invalid_value in invalid_values.items():
            with self.subTest(field=field_name):
                invalid_response = self.valid_response | {field_name: invalid_value}
                with self.assertRaises(ValidationError):
                    SQLResponse.model_validate(invalid_response)

    def test_rejects_non_string_list_items(self) -> None:
        invalid_values = {
            "tables_used": ["users", 7],
            "conditions_applied": ["age > 25", None],
        }

        for field_name, invalid_value in invalid_values.items():
            with self.subTest(field=field_name):
                invalid_response = self.valid_response | {field_name: invalid_value}
                with self.assertRaises(ValidationError):
                    SQLResponse.model_validate(invalid_response)

    def test_rejects_empty_or_whitespace_only_explanation(self) -> None:
        for explanation in ("", "   ", "\t\n"):
            with self.subTest(explanation=repr(explanation)):
                invalid_response = self.valid_response | {"explanation": explanation}
                with self.assertRaises(ValidationError):
                    SQLResponse.model_validate(invalid_response)

    def test_rejects_unexpected_fields(self) -> None:
        invalid_response = self.valid_response | {"status": "ok"}

        with self.assertRaises(ValidationError):
            SQLResponse.model_validate(invalid_response)


if __name__ == "__main__":
    unittest.main()

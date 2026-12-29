"""Stage 11 end-to-end evaluation cases using offline provider mocks."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from text_to_sql.application import generate_sql
from text_to_sql.cache import DisabledSQLResponseCache
from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import (
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
    OpenAIProvider,
)
from text_to_sql.observability import Observability


class Stage11EvaluationTests(unittest.TestCase):
    def setUp(self) -> None:
        observability_patcher = patch(
            "text_to_sql.application.create_observability",
            return_value=Observability(),
        )
        observability_patcher.start()
        self.addCleanup(observability_patcher.stop)
        cache_patcher = patch(
            "text_to_sql.application.cache_from_env",
            return_value=DisabledSQLResponseCache(),
        )
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)

    @staticmethod
    def make_response(
        sql_query: str,
        explanation: str,
        tables_used: list[str],
        conditions_applied: list[str],
    ) -> SQLResponse:
        return SQLResponse(
            sql_query=sql_query,
            explanation=explanation,
            tables_used=tables_used,
            conditions_applied=conditions_applied,
        )

    def assert_safe_failure(self, response: SQLResponse) -> None:
        self.assertEqual(response.sql_query, "")
        self.assertTrue(response.explanation.strip())
        self.assertEqual(response.tables_used, [])
        self.assertEqual(response.conditions_applied, [])
        self.assertEqual(
            list(response.model_dump()),
            ["sql_query", "explanation", "tables_used", "conditions_applied"],
        )

    def test_01_clear_request_generates_valid_sql_from_ddl(self) -> None:
        provider = Mock()
        provider.parse_response.return_value = self.make_response(
            "SELECT * FROM users WHERE age > 25;",
            "This retrieves users whose age is greater than 25.",
            ["users"],
            ["age > 25"],
        )
        result = generate_sql(
            """CREATE TABLE users (
                id INTEGER,
                name VARCHAR(100),
                age INTEGER,
                city VARCHAR(100)
            );""",
            "Show users older than 25.",
            provider=provider,
        )

        self.assertEqual(result.sql_query, "SELECT * FROM users WHERE age > 25;")
        self.assertEqual(result.tables_used, ["users"])
        self.assertEqual(result.conditions_applied, ["age > 25"])
        provider.parse_response.assert_called_once()

    def test_01b_clear_request_works_with_supported_schema_format(self) -> None:
        provider = Mock()
        provider.parse_response.return_value = self.make_response(
            "SELECT * FROM users WHERE age > 25;",
            "This retrieves users whose age is greater than 25.",
            ["users"],
            ["age > 25"],
        )

        result = generate_sql(
            "Table users(id, name, age: INTEGER, city)",
            "Show users older than 25.",
            provider=provider,
        )

        self.assertEqual(result.sql_query, "SELECT * FROM users WHERE age > 25;")
        self.assertEqual(result.tables_used, ["users"])
        self.assertEqual(result.conditions_applied, ["age > 25"])
        self.assertIn("age is greater than 25", result.explanation)

    def test_02_missing_column_is_named_and_candidate_sql_fails_closed(
        self,
    ) -> None:
        provider = Mock()
        provider.parse_response.return_value = self.make_response(
            "SELECT * FROM users WHERE age > 25;",
            "This retrieves users older than 25.",
            ["users"],
            ["age > 25"],
        )
        result = generate_sql(
            "CREATE TABLE users (id INTEGER, name VARCHAR(100));",
            "Show users older than 25.",
            provider=provider,
        )

        self.assert_safe_failure(result)
        self.assertIn("'age'", result.explanation)
        self.assertIn("'users'", result.explanation)
        provider.parse_response.assert_called_once()

    def test_03_ambiguous_request_safe_failure_is_preserved(
        self,
    ) -> None:
        provider = Mock()
        safe_failure = self.make_response(
            "",
            "The meaning of 'recent' is undefined; please provide a date range.",
            [],
            [],
        )
        provider.parse_response.return_value = safe_failure
        result = generate_sql(
            "CREATE TABLE users (id INTEGER, name VARCHAR(100), age INTEGER, city VARCHAR(100));",
            "Show recent users.",
            provider=provider,
        )

        self.assertIs(result, safe_failure)
        self.assert_safe_failure(result)
        self.assertIn("recent", result.explanation)
        self.assertIn("date range", result.explanation)
        provider.parse_response.assert_called_once()

    def test_03b_prompt_and_mocked_safe_failure_cover_recent_semantics(self) -> None:
        provider = Mock()
        safe_failure = self.make_response(
            "",
            "The meaning of 'recent' is undefined; please provide a date range.",
            [],
            [],
        )
        provider.parse_response.return_value = safe_failure

        result = generate_sql(
            "Table users(id, name, age: INTEGER, city)",
            "Show recent users.",
            provider=provider,
        )

        self.assertIs(result, safe_failure)
        self.assert_safe_failure(result)
        self.assertIn("date range", result.explanation)
        self.assertIn("recent", provider.parse_response.call_args.kwargs["instructions"])

    def test_04_empty_question_returns_validation_failure_without_provider_call(
        self,
    ) -> None:
        provider = Mock()
        result = generate_sql("Table users(id, name)", "   ", provider=provider)

        self.assert_safe_failure(result)
        self.assertEqual(
            result.explanation,
            "Question input error: provide a non-empty question.",
        )
        provider.parse_response.assert_not_called()

    def test_05_empty_schema_returns_validation_failure_without_provider_call(
        self,
    ) -> None:
        provider = Mock()
        result = generate_sql("\n  ", "Show users.", provider=provider)

        self.assert_safe_failure(result)
        self.assertEqual(
            result.explanation,
            "Schema input error: schema must contain at least one table declaration",
        )
        provider.parse_response.assert_not_called()

    def test_06_malformed_ddl_is_rejected_without_provider_call(self) -> None:
        provider = Mock()
        result = generate_sql(
            "CREATE TABLE users (id INTEGER, name VARCHAR(100)",
            "Show users.",
            provider=provider,
        )

        self.assert_safe_failure(result)
        self.assertIn("complete CREATE TABLE statements", result.explanation)
        provider.parse_response.assert_not_called()

    def test_07_join_without_declared_relationship_requests_clarification(self) -> None:
        provider = Mock()
        provider.parse_response.return_value = self.make_response(
            "SELECT users.name, departments.department_name "
            "FROM users JOIN departments "
            "ON users.department_id = departments.id",
            "This returns each user's department name.",
            ["users", "departments"],
            [],
        )
        result = generate_sql(
            """CREATE TABLE users (
                id INTEGER,
                name VARCHAR(100),
                department_id INTEGER
            );
            CREATE TABLE departments (
                id INTEGER,
                department_name VARCHAR(100)
            );""",
            "Show each user's name and their department name.",
            provider=provider,
        )

        self.assert_safe_failure(result)
        self.assertIn("no matching declared foreign key", result.explanation)
        self.assertIn("'users'", result.explanation)
        self.assertIn("'departments'", result.explanation)
        self.assertIn("clarify the request", result.explanation)
        provider.parse_response.assert_called_once()

    def test_07b_explicit_foreign_key_allows_the_matching_join(self) -> None:
        provider = Mock()
        join_sql = (
            "SELECT users.name, departments.department_name "
            "FROM users JOIN departments "
            "ON users.department_id = departments.id"
        )
        provider.parse_response.return_value = self.make_response(
            join_sql,
            "This returns each user's department name.",
            ["users", "departments"],
            [],
        )

        result = generate_sql(
            "CREATE TABLE users (id INTEGER, name VARCHAR(100), department_id INTEGER, "
            "FOREIGN KEY (department_id) REFERENCES departments(id));\n"
            "CREATE TABLE departments (id INTEGER, department_name VARCHAR(100));",
            "Show each user's name and their department name.",
            provider=provider,
        )

        self.assertEqual(result.sql_query, join_sql)

    def test_08_unknown_table_candidate_is_rejected(self) -> None:
        provider = Mock()
        provider.parse_response.return_value = self.make_response(
            "SELECT * FROM orders",
            "This retrieves all orders.",
            ["orders"],
            [],
        )
        result = generate_sql(
            "CREATE TABLE users (id INTEGER, name VARCHAR(100));",
            "Show all orders.",
            provider=provider,
        )

        self.assert_safe_failure(result)
        self.assertIn("table 'orders' is not present", result.explanation)

    def test_09_invalid_sql_response_is_rejected_with_safe_explanation(self) -> None:
        provider = Mock()
        provider.parse_response.return_value = self.make_response(
            "SELEC name FORM users;",
            "This retrieves user names.",
            ["users"],
            [],
        )

        result = generate_sql(
            "Table users(id, name)", "Show user names.", provider=provider
        )

        self.assert_safe_failure(result)
        self.assertEqual(
            result.explanation,
            "SQL syntax validation failed: the generated SQL could not be parsed.",
        )

    def test_10_mocked_api_failure_categories_are_safe(self) -> None:
        failures = (
            (LLMProviderError("timeout secret"), "LLM provider error:"),
            (LLMProviderError("authentication secret"), "LLM provider error:"),
            (LLMRateLimitError("rate-limit secret"), "LLM provider error:"),
            (LLMProviderError("service-unavailable secret"), "LLM provider error:"),
        )

        for error, expected_prefix in failures:
            with self.subTest(error_type=type(error).__name__, detail=str(error)):
                provider = Mock()
                provider.parse_response.side_effect = error
                result = generate_sql(
                    "Table users(id, name)",
                    "Show user names.",
                    provider=provider,
                )

                self.assert_safe_failure(result)
                self.assertTrue(result.explanation.startswith(expected_prefix))
                self.assertNotIn("secret", result.explanation)

    def test_11_malformed_structured_responses_are_controlled_failures(self) -> None:
        malformed_outputs = (
            None,
            {"sql_query": "SELECT id FROM users"},
            {
                "sql_query": 7,
                "explanation": "Wrong scalar type.",
                "tables_used": [],
                "conditions_applied": [],
            },
            "not valid JSON",
            [],
        )

        for output_parsed in malformed_outputs:
            with self.subTest(output_type=type(output_parsed).__name__):
                sdk_client = Mock()
                sdk_client.responses.parse.return_value = SimpleNamespace(
                    status="completed",
                    output_parsed=output_parsed,
                    output=[],
                )
                provider = OpenAIProvider(client=sdk_client, model="test-model")

                result = generate_sql(
                    "Table users(id, name)",
                    "Show user names.",
                    provider=provider,
                )

                self.assert_safe_failure(result)
                self.assertEqual(
                    result.explanation,
                    "LLM response error: no usable structured response was returned.",
                )


if __name__ == "__main__":
    unittest.main()

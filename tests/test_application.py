"""Offline tests for end-to-end application orchestration."""

import json
import unittest
from unittest.mock import Mock, patch

from text_to_sql.application import generate_sql
from text_to_sql.cache import DisabledSQLResponseCache
from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import (
    LLMClientError,
    LLMConfigurationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
)
from text_to_sql.observability import Observability
from text_to_sql.validation.result import SQLValidationError


class GenerateSQLTests(unittest.TestCase):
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
        self.schema_text = "Table users(id, age: INTEGER)"
        self.question = "Show users older than 25."
        self.provider = Mock()

    def test_pipeline_tests_do_not_initialize_langfuse_with_configured_credentials(self) -> None:
        self.provider.parse_response.return_value = SQLResponse(
            sql_query="SELECT * FROM users WHERE age > 25;",
            explanation="This returns users older than 25.",
            tables_used=["users"],
            conditions_applied=["age > 25"],
        )
        with (
            patch.dict(
                "os.environ",
                {
                    "LANGFUSE_PUBLIC_KEY": "offline-test-public-key",
                    "LANGFUSE_SECRET_KEY": "offline-test-secret-key",
                },
            ),
            patch("text_to_sql.observability._get_langfuse_client") as client_factory,
        ):
            response = generate_sql(
                self.schema_text,
                self.question,
                provider=self.provider,
            )

        self.assertTrue(response.sql_query)
        client_factory.assert_not_called()

    def assert_safe_failure_contract(
        self, response: SQLResponse, explanation_prefix: str
    ) -> None:
        self.assertIsInstance(response, SQLResponse)
        self.assertEqual(response.sql_query, "")
        self.assertTrue(response.explanation.startswith(explanation_prefix))
        self.assertEqual(response.tables_used, [])
        self.assertEqual(response.conditions_applied, [])
        self.assertEqual(
            list(response.model_dump()),
            ["sql_query", "explanation", "tables_used", "conditions_applied"],
        )

    def test_blank_or_non_string_question_returns_safe_failure_without_provider_call(
        self,
    ) -> None:
        for question in ("", "   ", "\t\n", None, 123):
            with self.subTest(question=question):
                result = generate_sql(
                    self.schema_text,
                    question,  # type: ignore[arg-type]
                    provider=self.provider,
                )

                self.assert_safe_failure_contract(result, "Question input error:")
                self.provider.parse_response.assert_not_called()

    def test_parses_builds_prompt_calls_provider_and_returns_response(self) -> None:
        expected = SQLResponse(
            sql_query="SELECT * FROM users WHERE age > 25;",
            explanation="This returns users older than 25.",
            tables_used=["users"],
            conditions_applied=["age > 25"],
        )
        self.provider.parse_response.return_value = expected

        result = generate_sql(self.schema_text, self.question, provider=self.provider)

        self.assertIs(result, expected)
        self.provider.parse_response.assert_called_once()
        call_kwargs = self.provider.parse_response.call_args.kwargs
        self.assertIn("stage11-v1", call_kwargs["instructions"])
        self.assertEqual(
            json.loads(call_kwargs["input_text"]),
            {
                "schema": [
                    {
                        "table_name": "users",
                        "columns": [
                            {"column_name": "id", "data_type": None},
                            {"column_name": "age", "data_type": "INTEGER"},
                        ],
                    }
                ],
                "foreign_keys": [],
                "question": self.question,
            },
        )

    def test_normalizes_empty_sql_and_clears_unsupported_metadata(self) -> None:
        safe_failure = SQLResponse(
            sql_query="",
            explanation="The requested age column is not in the schema.",
            tables_used=["users"],
            conditions_applied=["age > 25"],
        )
        self.provider.parse_response.return_value = safe_failure

        result = generate_sql(self.schema_text, self.question, provider=self.provider)

        self.assertIsNot(result, safe_failure)
        self.assertEqual(result.sql_query, "")
        self.assertEqual(
            result.explanation,
            "The requested age column is not in the schema.",
        )
        self.assertEqual(result.tables_used, [])
        self.assertEqual(result.conditions_applied, [])
        self.assertEqual(
            list(result.model_dump()),
            ["sql_query", "explanation", "tables_used", "conditions_applied"],
        )

    def test_normalizes_whitespace_only_sql_and_preserves_explanation(self) -> None:
        self.provider.parse_response.return_value = SQLResponse(
            sql_query=" \t\n ",
            explanation="The requested filter value is missing.",
            tables_used=["users"],
            conditions_applied=["city = 'unknown'"],
        )

        result = generate_sql(self.schema_text, self.question, provider=self.provider)

        self.assertEqual(result.sql_query, "")
        self.assertEqual(result.explanation, "The requested filter value is missing.")
        self.assertEqual(result.tables_used, [])
        self.assertEqual(result.conditions_applied, [])

    def test_preserves_already_normalized_safe_failure(self) -> None:
        safe_failure = SQLResponse(
            sql_query="",
            explanation="The term recent is undefined.",
            tables_used=[],
            conditions_applied=[],
        )
        self.provider.parse_response.return_value = safe_failure

        result = generate_sql(self.schema_text, "Show recent users", provider=self.provider)

        self.assertIs(result, safe_failure)

    def test_skips_sql_validation_for_stage_7_safe_failure(self) -> None:
        safe_failure = SQLResponse(
            sql_query="",
            explanation="The term recent is undefined.",
            tables_used=[],
            conditions_applied=[],
        )
        self.provider.parse_response.return_value = safe_failure

        with (
            patch("text_to_sql.application.validate_sql_syntax") as validate_syntax,
            patch(
                "text_to_sql.application.validate_schema_references"
            ) as validate_references,
        ):
            result = generate_sql(
                self.schema_text, "Show recent users", provider=self.provider
            )

        self.assertIs(result, safe_failure)
        validate_syntax.assert_not_called()
        validate_references.assert_not_called()

    def test_returns_validation_failure_as_safe_response(self) -> None:
        self.provider.parse_response.return_value = SQLResponse(
            sql_query="SELECT email FROM users",
            explanation="This retrieves users by email.",
            tables_used=["users"],
            conditions_applied=[],
        )

        result = generate_sql(self.schema_text, self.question, provider=self.provider)

        self.assertEqual(result.sql_query, "")
        self.assertIn("column reference", result.explanation)
        self.assertEqual(result.tables_used, [])
        self.assertEqual(result.conditions_applied, [])
        self.assertEqual(
            list(result.model_dump()),
            ["sql_query", "explanation", "tables_used", "conditions_applied"],
        )

    def test_syntax_failure_becomes_safe_response(self) -> None:
        self.provider.parse_response.return_value = SQLResponse(
            sql_query="SELECT * FROM",
            explanation="This retrieves all users.",
            tables_used=["users"],
            conditions_applied=[],
        )

        result = generate_sql(self.schema_text, self.question, provider=self.provider)

        self.assertEqual(result.sql_query, "")
        self.assertIn("syntax validation failed", result.explanation)
        self.assertEqual(result.tables_used, [])
        self.assertEqual(result.conditions_applied, [])

    def test_validation_failure_does_not_expose_exception_details(self) -> None:
        self.provider.parse_response.return_value = SQLResponse(
            sql_query="SELECT email FROM users",
            explanation="Model explanation.",
            tables_used=["users"],
            conditions_applied=[],
        )

        with patch(
            "text_to_sql.application.validate_schema_references",
            side_effect=SQLValidationError("Safe validation message."),
        ):
            result = generate_sql(
                self.schema_text, self.question, provider=self.provider
            )

        self.assertEqual(result.sql_query, "")
        self.assertEqual(result.explanation, "Safe validation message.")
        self.assertEqual(result.tables_used, [])
        self.assertEqual(result.conditions_applied, [])

    def test_mocked_ambiguous_scenarios_return_safe_failures(self) -> None:
        scenarios = (
            ("missing table", "Show customers", "Table customers is missing."),
            ("missing column", "Show users by email", "Column email is missing."),
            ("recent", "Show recent users", "The term recent needs a date range."),
            ("top", "Show top users", "The ranking metric and limit are unclear."),
            ("active", "Show active users", "The meaning of active is undefined."),
            (
                "missing filter value",
                "Show users from a city",
                "The city filter value is missing.",
            ),
            (
                "unsupported join",
                "Show each user's orders",
                "The relationship needed for this join was not supplied.",
            ),
            (
                "unanswerable request",
                "Show each user's favorite color",
                "Favorite color is not available in the schema.",
            ),
        )

        for label, question, explanation in scenarios:
            with self.subTest(scenario=label):
                self.provider.parse_response.return_value = SQLResponse(
                    sql_query="",
                    explanation=explanation,
                    tables_used=[],
                    conditions_applied=[],
                )

                result = generate_sql(self.schema_text, question, provider=self.provider)

                self.assertEqual(result.sql_query, "")
                self.assertEqual(result.explanation, explanation)
                self.assertEqual(result.tables_used, [])
                self.assertEqual(result.conditions_applied, [])

    def test_schema_parse_error_returns_safe_response_without_provider_call(self) -> None:
        result = generate_sql(
            "Table users(id,,age)", self.question, provider=self.provider
        )

        self.assert_safe_failure_contract(result, "Schema input error:")
        self.provider.parse_response.assert_not_called()

    def test_converts_controlled_llm_errors_without_exposing_raw_details(self) -> None:
        scenarios = (
            (
                LLMConfigurationError("secret configuration details"),
                "LLM configuration error:",
            ),
            (
                LLMRateLimitError("secret rate limit details"),
                "LLM provider error:",
            ),
            (LLMProviderError("secret provider response"), "LLM provider error:"),
            (
                LLMResponseError("secret refusal or response details"),
                "LLM response error:",
            ),
            (LLMClientError("secret client detail"), "LLM client error:"),
        )

        for error, explanation_prefix in scenarios:
            with self.subTest(error_type=type(error).__name__):
                self.provider.parse_response.side_effect = error

                result = generate_sql(
                    self.schema_text, self.question, provider=self.provider
                )

                self.assert_safe_failure_contract(result, explanation_prefix)
                self.assertNotIn("secret", result.explanation)

    def test_default_provider_configuration_error_returns_safe_failure(self) -> None:
        with patch(
            "text_to_sql.application.provider_from_env",
            side_effect=LLMConfigurationError("raw configuration detail"),
        ):
            result = generate_sql(self.schema_text, self.question)

        self.assert_safe_failure_contract(result, "LLM configuration error:")
        self.assertNotIn("raw configuration detail", result.explanation)

    def test_unexpected_programming_error_is_not_caught(self) -> None:
        programming_error = RuntimeError("unexpected test failure")
        self.provider.parse_response.side_effect = programming_error

        with self.assertRaises(RuntimeError) as raised:
            generate_sql(self.schema_text, self.question, provider=self.provider)

        self.assertIs(raised.exception, programming_error)

    def test_creates_default_provider_when_none_is_injected(self) -> None:
        expected = SQLResponse(
            sql_query="",
            explanation="No query is needed for this test.",
            tables_used=[],
            conditions_applied=[],
        )
        default_provider = Mock()
        default_provider.parse_response.return_value = expected

        with patch(
            "text_to_sql.application.provider_from_env",
            return_value=default_provider,
        ) as from_env:
            result = generate_sql(self.schema_text, self.question)

        from_env.assert_called_once_with()
        default_provider.parse_response.assert_called_once()
        self.assertIs(result, expected)


if __name__ == "__main__":
    unittest.main()

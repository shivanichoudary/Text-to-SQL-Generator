"""Offline Gradio UI tests using mocked provider responses."""

import unittest
from unittest.mock import Mock, patch

import gradio as gr

from app import demo, handle_generate, launch_app
from text_to_sql.cache import DisabledSQLResponseCache
from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import LLMProviderError
from text_to_sql.observability import Observability


class GradioAppTests(unittest.TestCase):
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
    def _provider_for(response: SQLResponse) -> Mock:
        provider = Mock()
        provider.parse_response.return_value = response
        return provider

    def test_builds_gradio_blocks_with_expected_inputs(self) -> None:
        self.assertIsInstance(demo, gr.Blocks)
        component_labels = {
            component.get("props", {}).get("label")
            for component in demo.config.get("components", [])
        }
        self.assertTrue(
            {
                "Database schema",
                "Question in plain English",
                "SQL query",
                "Explanation",
                "Tables used",
                "Conditions applied",
                "Cache status",
                "Guardrail status",
            }.issubset(component_labels)
        )

    def test_launch_opens_local_browser_once_after_gradio_startup(self) -> None:
        with patch.object(demo, "launch") as launch:
            launch_app()

        launch.assert_called_once()
        self.assertIs(launch.call_args.kwargs["inbrowser"], True)
        self.assertEqual(launch.call_args.kwargs["server_name"], "127.0.0.1")
        self.assertEqual(launch.call_args.kwargs["server_port"], 7860)

    def test_successful_request_displays_all_response_fields(self) -> None:
        provider = self._provider_for(
            SQLResponse(
                sql_query="SELECT * FROM users WHERE age > 25;",
                explanation="This retrieves users whose age is above 25.",
                tables_used=["users"],
                conditions_applied=["age > 25"],
            )
        )

        with patch("text_to_sql.application.provider_from_env", return_value=provider):
            result = handle_generate(
                "Table users(id, age: INTEGER)",
                "Show users older than 25",
            )

        self.assertEqual(
            result,
            (
                "SELECT * FROM users WHERE age > 25;",
                "This retrieves users whose age is above 25.",
                "users",
                "age > 25",
                "DISABLED",
                "PASSED",
                "",
            ),
        )
        provider.parse_response.assert_called_once()

    def test_missing_column_is_returned_as_safe_failure(self) -> None:
        provider = self._provider_for(
            SQLResponse(
                sql_query="SELECT * FROM users WHERE age > 25;",
                explanation="This retrieves users older than 25.",
                tables_used=["users"],
                conditions_applied=["age > 25"],
            )
        )

        with patch("text_to_sql.application.provider_from_env", return_value=provider):
            result = handle_generate(
                "Table users(id, name)",
                "Show users older than 25",
            )

        self.assertEqual(result[0], "")
        self.assertIn("'age'", result[1])
        self.assertIn("'users'", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "BLOCKED"))
        self.assertIn("Guardrail blocked", result[6])
        self.assertIn("Output guardrail", result[6])

    def test_ambiguous_request_displays_model_safe_failure(self) -> None:
        provider = self._provider_for(
            SQLResponse(
                sql_query="",
                explanation="Please clarify what date range ‘recent’ means.",
                tables_used=[],
                conditions_applied=[],
            )
        )

        with patch("text_to_sql.application.provider_from_env", return_value=provider):
            result = handle_generate(
                "Table users(id, name, age, city)",
                "Show recent users",
            )

        self.assertEqual(result[0], "")
        self.assertIn("clarify", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "PASSED"))
        self.assertEqual(result[6], "")

    def test_invalid_schema_is_displayed_without_provider_call(self) -> None:
        with patch("text_to_sql.application.provider_from_env") as provider_factory:
            result = handle_generate("not a supported schema", "Show users")

        self.assertEqual(result[0], "")
        self.assertIn("Schema input error", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "BLOCKED"))
        self.assertIn("Guardrail blocked", result[6])
        provider_factory.assert_not_called()

    def test_empty_question_is_displayed_without_provider_call(self) -> None:
        with patch("text_to_sql.application.provider_from_env") as provider_factory:
            result = handle_generate("Table users(id, name)", "   ")

        self.assertEqual(result[0], "")
        self.assertIn("Question input error", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "BLOCKED"))
        self.assertIn("Guardrail blocked", result[6])
        provider_factory.assert_not_called()

    def test_empty_schema_is_displayed_without_provider_call(self) -> None:
        with patch("text_to_sql.application.provider_from_env") as provider_factory:
            result = handle_generate("", "Show users")

        self.assertEqual(result[0], "")
        self.assertIn("Schema input error", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "BLOCKED"))
        self.assertIn("Guardrail blocked", result[6])
        provider_factory.assert_not_called()

    def test_destructive_request_shows_guardrail_alert_without_provider_call(self) -> None:
        with patch("text_to_sql.application.provider_from_env") as provider_factory:
            result = handle_generate("Table users(id, name)", "Delete all users")

        self.assertEqual(result[0], "")
        self.assertIn("read-only SELECT", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "BLOCKED"))
        self.assertIn("Guardrail blocked", result[6])
        provider_factory.assert_not_called()

    def test_provider_error_is_safe_and_does_not_expose_raw_details(self) -> None:
        provider = Mock()
        provider.parse_response.side_effect = LLMProviderError(
            "secret response detail and internal provider path"
        )

        with patch("text_to_sql.application.provider_from_env", return_value=provider):
            result = handle_generate("Table users(id)", "Show users")

        self.assertEqual(result[0], "")
        self.assertIn("LLM provider error", result[1])
        self.assertNotIn("secret response detail", result[1])
        self.assertNotIn("internal provider path", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "PASSED"))
        self.assertEqual(result[6], "")

    def test_unexpected_error_shows_only_generic_message(self) -> None:
        with patch("app.generate_sql", side_effect=RuntimeError("secret path and token")):
            result = handle_generate("Table users(id)", "Show users")

        self.assertEqual(result[0], "")
        self.assertIn("unexpected app error", result[1])
        self.assertNotIn("secret path and token", result[1])
        self.assertEqual(result[2:6], ("None", "None", "DISABLED", "PASSED"))
        self.assertEqual(result[6], "")


if __name__ == "__main__":
    unittest.main()

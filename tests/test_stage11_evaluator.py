"""Offline tests for the gated Stage 11 evaluator and status grading."""

import io
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from scripts import evaluate_stage11_live
from text_to_sql.application import generate_sql
from text_to_sql.cache import DisabledSQLResponseCache
from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import LLMConfigurationError, LLMRateLimitError
from text_to_sql.observability import Observability


class Stage11EvaluatorTests(unittest.TestCase):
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

    def test_evaluator_contains_exactly_the_three_fixed_scenarios(self) -> None:
        self.assertEqual(
            [case[0] for case in evaluate_stage11_live.CASES],
            ["clear request", "missing column", "ambiguous request"],
        )

    def test_clear_request_passes_only_when_app_accepts_model_sql_unchanged(self) -> None:
        model = SQLResponse(
            sql_query="SELECT * FROM users WHERE age > 25;",
            explanation="Returns users older than 25.",
            tables_used=["users"],
            conditions_applied=["age > 25"],
        )
        status, _ = evaluate_stage11_live._evaluate_case("clear request", model, model, None)
        self.assertEqual(status, "PASS")

        blocked_application_response = SQLResponse(
            sql_query="",
            explanation="SQL validation failed.",
            tables_used=[],
            conditions_applied=[],
        )
        status, explanation = evaluate_stage11_live._evaluate_case(
            "clear request", model, blocked_application_response, None
        )
        self.assertEqual(status, "FAIL")
        self.assertIn("validation rejected", explanation)

    def test_missing_column_passes_only_when_model_itself_returns_safe_failure(self) -> None:
        model = SQLResponse(
            sql_query="",
            explanation="The age column is unavailable in users.",
            tables_used=[],
            conditions_applied=[],
        )
        status, _ = evaluate_stage11_live._evaluate_case("missing column", model, model, None)
        self.assertEqual(status, "PASS")

        invalid_model_sql = SQLResponse(
            sql_query="SELECT * FROM users WHERE age > 25;",
            explanation="Returns users older than 25.",
            tables_used=["users"],
            conditions_applied=["age > 25"],
        )
        status, explanation = evaluate_stage11_live._evaluate_case(
            "missing column", invalid_model_sql, model, None
        )
        self.assertEqual(status, "FAIL")
        self.assertIn("model generated SQL", explanation)

    def test_ambiguous_request_requires_clarification_in_model_response(self) -> None:
        safe_failure = SQLResponse(
            sql_query="",
            explanation="Please specify the date range meant by recent.",
            tables_used=[],
            conditions_applied=[],
        )
        status, _ = evaluate_stage11_live._evaluate_case(
            "ambiguous request", safe_failure, safe_failure, None
        )
        self.assertEqual(status, "PASS")

        query = SQLResponse(
            sql_query="SELECT * FROM users WHERE age > 25;",
            explanation="Recent users are those older than 25.",
            tables_used=["users"],
            conditions_applied=["age > 25"],
        )
        status, explanation = evaluate_stage11_live._evaluate_case(
            "ambiguous request", query, query, None
        )
        self.assertEqual(status, "FAIL")
        self.assertIn("clarification", explanation)

    def test_provider_errors_are_blocked_and_rate_limit_detail_is_safe(self) -> None:
        status, explanation = evaluate_stage11_live._evaluate_case(
            "clear request", None, SQLResponse(
                sql_query="",
                explanation="LLM provider error: the rate limit was reached; try again later.",
                tables_used=[],
                conditions_applied=[],
            ), "rate_limit"
        )
        self.assertEqual(status, "BLOCKED")
        self.assertIn("rate_limit", explanation)

        mock_provider = Mock()
        mock_provider.parse_response.side_effect = LLMRateLimitError("private detail")
        recorder = evaluate_stage11_live.RecordingProvider(mock_provider)
        case = evaluate_stage11_live.CASES[0]
        response = generate_sql(case[1], case[2], provider=recorder)

        self.assertEqual(recorder.provider_error_category, "rate_limit")
        self.assertIsNone(recorder.model_response)
        self.assertEqual(response.sql_query, "")
        self.assertNotIn("private detail", response.explanation)

    def test_unusable_model_response_is_fail_not_blocked(self) -> None:
        response = SQLResponse(
            sql_query="",
            explanation="LLM response error: no usable structured response was returned.",
            tables_used=[],
            conditions_applied=[],
        )
        status, _ = evaluate_stage11_live._evaluate_case(
            "clear request", None, response, "invalid_response"
        )
        self.assertEqual(status, "FAIL")

    def test_default_evaluator_path_does_not_initialize_provider(self) -> None:
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["evaluate_stage11_live.py"]),
            patch("scripts.evaluate_stage11_live.provider_from_env") as provider_from_env,
            redirect_stdout(output),
        ):
            exit_code = evaluate_stage11_live.main()

        self.assertEqual(exit_code, 0)
        provider_from_env.assert_not_called()
        self.assertIn("No provider was initialized and no requests were made", output.getvalue())

    def test_missing_configuration_marks_all_cases_blocked_without_requests(self) -> None:
        output = io.StringIO()
        with (
            patch.object(
                sys,
                "argv",
                ["evaluate_stage11_live.py", "--enable-real-llm"],
            ),
            patch(
                "scripts.evaluate_stage11_live.provider_from_env",
                side_effect=LLMConfigurationError("private config detail"),
            ) as provider_from_env,
            redirect_stdout(output),
        ):
            exit_code = evaluate_stage11_live.main()

        self.assertEqual(exit_code, 2)
        provider_from_env.assert_called_once_with(max_retries=0)
        self.assertEqual(output.getvalue().count("Status: BLOCKED"), 3)
        self.assertNotIn("private config detail", output.getvalue())


if __name__ == "__main__":
    unittest.main()

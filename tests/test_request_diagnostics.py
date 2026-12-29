"""Offline tests for privacy-safe completed-request diagnostics."""

import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from app import handle_generate
from text_to_sql.application import generate_sql
from text_to_sql.cache import CacheLookup, DisabledSQLResponseCache
from text_to_sql.contracts import SQLResponse
from text_to_sql.observability import Observability, _emit_local_request_diagnostic


SCHEMA = "Table users(id, name, age: INTEGER, city)"
QUESTION = "Show users older than 25"


def valid_response() -> SQLResponse:
    return SQLResponse(
        sql_query="SELECT * FROM users WHERE age > 25;",
        explanation="This retrieves users older than 25.",
        tables_used=["users"],
        conditions_applied=["age > 25"],
    )


class FakeProvider:
    provider_name = "test-provider"
    model = "test-model"

    def __init__(self) -> None:
        self.calls = 0

    def parse_response(self, *, instructions: str, input_text: str) -> SQLResponse:
        self.calls += 1
        return valid_response()


class HitCache:
    def get(self, key: str) -> CacheLookup:
        return CacheLookup(response=valid_response(), status="hit")

    def set(self, key: str, response: SQLResponse) -> str:
        return "stored"

    def delete(self, key: str) -> None:
        return


class RequestDiagnosticsTests(unittest.TestCase):
    def test_local_log_emits_json_diagnostic_record(self) -> None:
        expected = {
            "request_id": "0123456789abcdef0123456789abcdef",
            "provider_name": "test-provider",
            "model_name": "test-model",
            "response_source": "live_provider",
            "cache_status": "MISS",
            "request_status": "success",
            "pydantic_validation": "passed",
            "sqlglot_validation": "passed",
            "schema_validation": "passed",
            "guardrail_outcome": "PASSED",
        }
        terminal = io.StringIO()
        with redirect_stderr(terminal):
            _emit_local_request_diagnostic(expected)

        line = terminal.getvalue().strip()
        self.assertTrue(line.startswith("text_to_sql_request_diagnostic "))
        serialized = line.split("text_to_sql_request_diagnostic ", 1)[1]
        self.assertEqual(json.loads(serialized), expected)

    def test_completed_gradio_callback_writes_one_terminal_record(self) -> None:
        terminal = io.StringIO()
        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch(
                "text_to_sql.application.cache_from_env",
                return_value=DisabledSQLResponseCache(),
            ),
            redirect_stderr(terminal),
        ):
            result = handle_generate("", "Show users")

        lines = terminal.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("text_to_sql_request_diagnostic "))
        record = json.loads(lines[0].split("text_to_sql_request_diagnostic ", 1)[1])
        self.assertEqual(record["request_status"], "failure")
        self.assertEqual(record["guardrail_outcome"], "BLOCKED")
        self.assertEqual(record["response_source"], "none")
        self.assertEqual(result[0], "")

    def run_with_diagnostic_capture(self, provider, cache):
        records = []
        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch("text_to_sql.application.cache_from_env", return_value=cache),
            patch(
                "text_to_sql.observability._emit_local_request_diagnostic",
                side_effect=lambda record: records.append(record),
            ),
        ):
            response = generate_sql(SCHEMA, QUESTION, provider=provider)
        return response, records

    def assert_success_diagnostic(self, record, *, source: str, cache_status: str) -> None:
        self.assertEqual(
            set(record),
            {
                "request_id",
                "provider_name",
                "model_name",
                "response_source",
                "cache_status",
                "request_status",
                "pydantic_validation",
                "sqlglot_validation",
                "schema_validation",
                "guardrail_outcome",
            },
        )
        self.assertRegex(record["request_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(record["provider_name"], "test-provider")
        self.assertEqual(record["model_name"], "test-model")
        self.assertEqual(record["response_source"], source)
        self.assertEqual(record["cache_status"], cache_status)
        self.assertEqual(record["request_status"], "success")
        self.assertEqual(record["pydantic_validation"], "passed")
        self.assertEqual(record["sqlglot_validation"], "passed")
        self.assertEqual(record["schema_validation"], "passed")
        self.assertEqual(record["guardrail_outcome"], "PASSED")
        serialized = repr(record)
        for private_value in (SCHEMA, QUESTION, valid_response().sql_query, valid_response().explanation):
            self.assertNotIn(private_value, serialized)

    def test_live_provider_success_records_allowlisted_diagnostics(self) -> None:
        provider = FakeProvider()
        response, records = self.run_with_diagnostic_capture(
            provider, DisabledSQLResponseCache()
        )

        self.assertEqual(response, valid_response())
        self.assertEqual(set(response.model_dump()), {
            "sql_query", "explanation", "tables_used", "conditions_applied"
        })
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(records), 1)
        self.assert_success_diagnostic(records[0], source="live_provider", cache_status="DISABLED")

    def test_cache_hit_success_records_source_and_skips_provider(self) -> None:
        provider = FakeProvider()
        response, records = self.run_with_diagnostic_capture(provider, HitCache())

        self.assertEqual(response, valid_response())
        self.assertEqual(provider.calls, 0)
        self.assertEqual(len(records), 1)
        self.assert_success_diagnostic(records[0], source="cache", cache_status="HIT")

    def test_diagnostic_failure_does_not_change_successful_response(self) -> None:
        provider = FakeProvider()
        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch(
                "text_to_sql.application.cache_from_env",
                return_value=DisabledSQLResponseCache(),
            ),
            patch(
                "text_to_sql.observability._emit_local_request_diagnostic",
                side_effect=RuntimeError("diagnostics unavailable"),
            ),
        ):
            response = generate_sql(SCHEMA, QUESTION, provider=provider)

        self.assertEqual(response, valid_response())
        self.assertEqual(provider.calls, 1)
        self.assertEqual(
            set(response.model_dump()),
            {"sql_query", "explanation", "tables_used", "conditions_applied"},
        )


if __name__ == "__main__":
    unittest.main()

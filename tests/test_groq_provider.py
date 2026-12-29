"""Offline tests for the Groq OpenAI-compatible provider adapter."""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from text_to_sql.contracts import SQLResponse
from text_to_sql.application import generate_sql
from text_to_sql.cache import DisabledSQLResponseCache
from text_to_sql.llm.client import (
    LLMConfigurationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
)
from text_to_sql.llm.groq import GROQ_BASE_URL, GroqProvider
from text_to_sql.observability import Observability


def _completion(content: str | None, *, finish_reason: str = "stop", refusal=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content, refusal=refusal),
            )
        ]
    )


class GroqProviderTests(unittest.TestCase):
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
        self.sdk_client = Mock()
        self.provider = GroqProvider(
            client=self.sdk_client,
            model="openai/gpt-oss-120b",
        )
        self.payload = {
            "sql_query": "SELECT * FROM users WHERE age > 25;",
            "explanation": "This returns users older than 25.",
            "tables_used": ["users"],
            "conditions_applied": ["age > 25"],
        }

    def test_from_env_uses_groq_endpoint_and_disables_retries_when_requested(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "GROQ_API_KEY": "unit-test-groq-key",
                    "GROQ_MODEL": "openai/gpt-oss-120b",
                },
            ),
            patch("text_to_sql.llm.groq.load_dotenv") as load_dotenv,
            patch("text_to_sql.llm.groq.OpenAI", return_value=self.sdk_client) as factory,
        ):
            provider = GroqProvider.from_env(max_retries=0)

        load_dotenv.assert_called_once_with(override=False)
        factory.assert_called_once_with(
            api_key="unit-test-groq-key",
            base_url=GROQ_BASE_URL,
            max_retries=0,
        )
        self.assertEqual(provider.model, "openai/gpt-oss-120b")

    def test_missing_groq_key_and_model_are_reported_without_creating_client(self) -> None:
        with (
            patch.dict(
                os.environ,
                {"GROQ_API_KEY": "", "GROQ_MODEL": ""},
            ),
            patch("text_to_sql.llm.groq.load_dotenv"),
            patch("text_to_sql.llm.groq.OpenAI") as factory,
        ):
            with self.assertRaises(LLMConfigurationError) as raised:
                GroqProvider.from_env()

        self.assertIn("GROQ_API_KEY", str(raised.exception))
        self.assertIn("GROQ_MODEL", str(raised.exception))
        self.assertNotIn("unit-test-groq-key", str(raised.exception))
        factory.assert_not_called()

    def test_rejects_example_placeholders_without_creating_client(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "GROQ_API_KEY": "your_groq_api_key",
                    "GROQ_MODEL": "your_supported_groq_model",
                },
            ),
            patch("text_to_sql.llm.groq.load_dotenv"),
            patch("text_to_sql.llm.groq.OpenAI") as factory,
        ):
            with self.assertRaises(LLMConfigurationError):
                GroqProvider.from_env()

        factory.assert_not_called()

    def test_uses_strict_json_schema_for_supported_model_and_validates_response(self) -> None:
        self.sdk_client.chat.completions.create.return_value = _completion(
            json.dumps(self.payload)
        )

        response = self.provider.parse_response(
            instructions="Return the SQLResponse object.",
            input_text="Show users older than 25.",
        )

        self.assertEqual(response, SQLResponse.model_validate(self.payload))
        self.sdk_client.chat.completions.create.assert_called_once_with(
            model="openai/gpt-oss-120b",
            messages=[
                {"role": "system", "content": "Return the SQLResponse object."},
                {"role": "user", "content": "Show users older than 25."},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "sql_response",
                    "strict": True,
                    "schema": SQLResponse.model_json_schema(),
                },
            },
        )

    def test_uses_json_object_mode_for_other_models_and_still_validates_locally(self) -> None:
        provider = GroqProvider(
            client=self.sdk_client,
            model="some-supported-json-mode-model",
        )
        self.sdk_client.chat.completions.create.return_value = _completion(
            json.dumps(self.payload)
        )

        response = provider.parse_response(instructions="system", input_text="user")

        self.assertEqual(response, SQLResponse.model_validate(self.payload))
        self.assertEqual(
            self.sdk_client.chat.completions.create.call_args.kwargs["response_format"],
            {"type": "json_object"},
        )

    def test_rejects_malformed_json_without_exposing_response_text(self) -> None:
        self.sdk_client.chat.completions.create.return_value = _completion(
            "{private malformed response"
        )

        with self.assertRaises(LLMResponseError) as raised:
            self.provider.parse_response(instructions="system", input_text="user")

        self.assertNotIn("private malformed response", str(raised.exception))

    def test_rejects_invalid_contract_even_when_json_is_valid(self) -> None:
        invalid = dict(self.payload)
        invalid["unexpected"] = "extra field"
        self.sdk_client.chat.completions.create.return_value = _completion(
            json.dumps(invalid)
        )

        with self.assertRaises(LLMResponseError):
            self.provider.parse_response(instructions="system", input_text="user")

    def test_invalid_groq_sql_still_fails_application_validation(self) -> None:
        invalid_sql_payload = {
            "sql_query": "DELETE FROM users;",
            "explanation": "This would delete users.",
            "tables_used": ["users"],
            "conditions_applied": [],
        }
        self.sdk_client.chat.completions.create.return_value = _completion(
            json.dumps(invalid_sql_payload)
        )

        response = generate_sql(
            "Table users(id, name)",
            "Show user names.",
            provider=self.provider,
        )

        self.assertEqual(response.sql_query, "")
        self.assertIn("only one read-only SELECT query is allowed", response.explanation)
        self.assertEqual(response.tables_used, [])
        self.assertEqual(response.conditions_applied, [])

    def test_successful_groq_sql_passes_the_existing_application_pipeline(self) -> None:
        self.sdk_client.chat.completions.create.return_value = _completion(
            json.dumps(self.payload)
        )

        response = generate_sql(
            "Table users(id, age)",
            "Show users older than 25.",
            provider=self.provider,
        )

        self.assertEqual(response.sql_query, self.payload["sql_query"])
        self.assertEqual(response.tables_used, ["users"])
        self.assertEqual(response.conditions_applied, ["age > 25"])

    def test_rejects_empty_choices_empty_content_refusal_and_truncation(self) -> None:
        cases = (
            (SimpleNamespace(choices=[]), "no choices"),
            (_completion(None), "no JSON content"),
            (_completion("{}", refusal="private refusal text"), "usable response"),
            (_completion("{", finish_reason="length"), "incomplete"),
        )
        for completion, message in cases:
            with self.subTest(message=message):
                self.sdk_client.chat.completions.create.return_value = completion
                with self.assertRaisesRegex(LLMResponseError, message) as raised:
                    self.provider.parse_response(instructions="system", input_text="user")
                self.assertNotIn("private refusal text", str(raised.exception))

    def test_maps_provider_errors_safely_including_rate_limits(self) -> None:
        error_cases = (
            ("APITimeoutError", LLMProviderError),
            ("APIConnectionError", LLMProviderError),
            ("RateLimitError", LLMRateLimitError),
            ("APIStatusError", LLMProviderError),
            ("APIError", LLMProviderError),
            ("OpenAIError", LLMProviderError),
        )

        for sdk_error_name, expected_error in error_cases:
            with self.subTest(sdk_error=sdk_error_name):
                class FakeSDKError(Exception):
                    pass

                self.sdk_client.chat.completions.create.side_effect = FakeSDKError(
                    "private provider detail and fake credential"
                )
                with patch(f"text_to_sql.llm.groq.openai.{sdk_error_name}", FakeSDKError):
                    with self.assertRaises(expected_error) as raised:
                        self.provider.parse_response(instructions="system", input_text="user")

                self.assertNotIn("private provider detail", str(raised.exception))
                self.assertNotIn("fake credential", str(raised.exception))
                self.sdk_client.chat.completions.create.side_effect = None


if __name__ == "__main__":
    unittest.main()

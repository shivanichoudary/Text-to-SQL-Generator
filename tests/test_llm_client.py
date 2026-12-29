"""Offline tests for the OpenAI structured-output adapter."""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import (
    LLMConfigurationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
    OpenAIProvider,
)


class OpenAIProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sdk_client = Mock()
        self.provider = OpenAIProvider(client=self.sdk_client, model="test-model")

    def test_from_env_loads_settings_and_creates_sdk_client(self) -> None:
        fake_key = "unit-test-key-not-a-real-credential"
        with (
            patch.dict(
                os.environ,
                {"OPENAI_API_KEY": fake_key, "OPENAI_MODEL": "test-model"},
            ),
            patch("text_to_sql.llm.client.load_dotenv") as load_dotenv,
            patch("text_to_sql.llm.client.OpenAI", return_value=self.sdk_client) as factory,
        ):
            provider = OpenAIProvider.from_env()

        load_dotenv.assert_called_once_with(override=False)
        factory.assert_called_once_with(api_key=fake_key)
        self.assertEqual(provider.model, "test-model")

    def test_from_env_rejects_missing_configuration_without_creating_client(self) -> None:
        with (
            patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "", "OPENAI_MODEL": ""},
            ),
            patch("text_to_sql.llm.client.load_dotenv"),
            patch("text_to_sql.llm.client.OpenAI") as factory,
        ):
            with self.assertRaises(LLMConfigurationError) as raised:
                OpenAIProvider.from_env()

        self.assertIn("OPENAI_API_KEY", str(raised.exception))
        self.assertIn("OPENAI_MODEL", str(raised.exception))
        factory.assert_not_called()

    def test_from_env_rejects_example_placeholders(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "replace_with_your_api_key",
                    "OPENAI_MODEL": "replace_with_model_name",
                },
            ),
            patch("text_to_sql.llm.client.load_dotenv"),
            patch("text_to_sql.llm.client.OpenAI") as factory,
        ):
            with self.assertRaises(LLMConfigurationError):
                OpenAIProvider.from_env()

        factory.assert_not_called()

    def test_from_env_can_disable_provider_retries_for_controlled_evaluation(self) -> None:
        with (
            patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "unit-test-key", "OPENAI_MODEL": "test-model"},
            ),
            patch("text_to_sql.llm.client.load_dotenv"),
            patch("text_to_sql.llm.client.OpenAI", return_value=self.sdk_client) as factory,
        ):
            OpenAIProvider.from_env(max_retries=0)

        factory.assert_called_once_with(api_key="unit-test-key", max_retries=0)

    def test_parses_structured_response_with_stage_two_contract(self) -> None:
        expected = SQLResponse(
            sql_query="",
            explanation="Structured response check succeeded.",
            tables_used=[],
            conditions_applied=[],
        )
        self.sdk_client.responses.parse.return_value = SimpleNamespace(
            status="completed",
            output_parsed=expected,
            output=[],
        )

        result = self.provider.parse_response(
            instructions="Return the requested structured test object.",
            input_text="Check the structured response path.",
        )

        self.assertEqual(result, expected)
        self.sdk_client.responses.parse.assert_called_once_with(
            model="test-model",
            input=[
                {
                    "role": "system",
                    "content": "Return the requested structured test object.",
                },
                {"role": "user", "content": "Check the structured response path."},
            ],
            text_format=SQLResponse,
        )

    def test_rejects_incomplete_response(self) -> None:
        self.sdk_client.responses.parse.return_value = SimpleNamespace(
            status="incomplete",
            output_parsed=None,
            output=[],
        )

        with self.assertRaisesRegex(LLMResponseError, "incomplete"):
            self.provider.parse_response(instructions="test", input_text="test")

    def test_rejects_refusal_without_exposing_refusal_text(self) -> None:
        self.sdk_client.responses.parse.return_value = SimpleNamespace(
            status="completed",
            output_parsed=None,
            output=[
                SimpleNamespace(
                    type="message",
                    content=[
                        SimpleNamespace(
                            type="refusal",
                            refusal="private provider refusal details",
                        )
                    ],
                )
            ],
        )

        with self.assertRaises(LLMResponseError) as raised:
            self.provider.parse_response(instructions="test", input_text="test")

        self.assertNotIn("private provider refusal details", str(raised.exception))

    def test_rejects_missing_parsed_output(self) -> None:
        self.sdk_client.responses.parse.return_value = SimpleNamespace(
            status="completed",
            output_parsed=None,
            output=[],
        )

        with self.assertRaisesRegex(LLMResponseError, "no parsed result"):
            self.provider.parse_response(instructions="test", input_text="test")

    def test_revalidates_parsed_output_with_sql_response(self) -> None:
        invalid_output = {
            "sql_query": 42,
            "explanation": "Bad type.",
            "tables_used": [],
            "conditions_applied": [],
        }
        self.sdk_client.responses.parse.return_value = SimpleNamespace(
            status="completed",
            output_parsed=invalid_output,
            output=[],
        )

        with self.assertRaisesRegex(LLMResponseError, "required response contract"):
            self.provider.parse_response(instructions="test", input_text="test")

    def test_maps_provider_errors_without_exposing_raw_details(self) -> None:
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

                self.sdk_client.responses.parse.side_effect = FakeSDKError(
                    "private raw provider detail and fake credential"
                )
                with patch(
                    f"text_to_sql.llm.client.openai.{sdk_error_name}",
                    FakeSDKError,
                ):
                    with self.assertRaises(expected_error) as raised:
                        self.provider.parse_response(instructions="test", input_text="test")

                self.assertNotIn("private raw provider detail", str(raised.exception))
                self.assertNotIn("fake credential", str(raised.exception))
                self.sdk_client.responses.parse.side_effect = None


if __name__ == "__main__":
    unittest.main()

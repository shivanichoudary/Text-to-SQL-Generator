"""Offline tests for sanitized provider error diagnostics."""

import logging
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import openai
from openai._exceptions import httpx2

from text_to_sql.llm.client import (
    LLMProviderError,
    LLMRateLimitError,
    OpenAIProvider,
    normalized_provider_error,
)
from text_to_sql.llm.groq import GroqProvider


_PRIVATE_MARKER = "synthetic-private-provider-detail-and-secret"


def _sdk_error(error_type: str) -> BaseException:
    request = httpx2.Request("POST", "https://example.invalid/v1/test")
    status_by_type = {
        "AuthenticationError": 401,
        "PermissionDeniedError": 403,
        "RateLimitError": 429,
        "BadRequestError": 400,
        "UnprocessableEntityError": 422,
        "APIStatusError": 503,
    }
    if error_type in status_by_type:
        status = status_by_type[error_type]
        response = httpx2.Response(status, request=request)
        error_class = getattr(openai, error_type)
        return error_class(
            _PRIVATE_MARKER,
            response=response,
            body={"error": _PRIVATE_MARKER},
        )
    if error_type == "APITimeoutError":
        return openai.APITimeoutError(request=request)
    if error_type == "APIConnectionError":
        return openai.APIConnectionError(request=request)
    return openai.APIError(
        _PRIVATE_MARKER,
        request=request,
        body={"error": _PRIVATE_MARKER},
    )


class ProviderDiagnosticTests(unittest.TestCase):
    def test_openai_and_groq_map_supported_sdk_errors_safely(self) -> None:
        cases = (
            ("AuthenticationError", "authentication", 401),
            ("PermissionDeniedError", "authentication", 403),
            ("RateLimitError", "rate_limit", 429),
            ("APITimeoutError", "timeout", None),
            ("APIConnectionError", "connection", None),
            ("BadRequestError", "invalid_request", 400),
            ("UnprocessableEntityError", "invalid_request", 422),
            ("APIStatusError", "api_status", 503),
            ("APIError", "unknown", None),
        )
        adapter_factories = (
            (
                "openai",
                lambda sdk: OpenAIProvider(client=sdk, model="test-model"),
                "responses.parse",
            ),
            (
                "groq",
                lambda sdk: GroqProvider(client=sdk, model="test-model"),
                "chat.completions.create",
            ),
        )

        with self.assertLogs("text_to_sql.provider", level=logging.WARNING) as captured:
            for provider_name, make_provider, call_path in adapter_factories:
                for error_type, category, status in cases:
                    with self.subTest(provider=provider_name, error_type=error_type):
                        sdk = Mock()
                        provider = make_provider(sdk)
                        target = sdk
                        for part in call_path.split("."):
                            target = getattr(target, part)
                        target.side_effect = _sdk_error(error_type)

                        with self.assertRaises(LLMProviderError) as raised:
                            provider.parse_response(
                                instructions="safe test instruction",
                                input_text="safe synthetic input",
                            )

                        self.assertEqual(raised.exception.error_category, category)
                        self.assertEqual(raised.exception.http_status, status)
                        if category == "rate_limit":
                            self.assertIsInstance(
                                raised.exception, LLMRateLimitError
                            )
                        else:
                            self.assertNotIsInstance(
                                raised.exception, LLMRateLimitError
                            )
                        self.assertNotIn(_PRIVATE_MARKER, str(raised.exception))
                        self.assertTrue(raised.exception.__suppress_context__)

        logged = "\n".join(captured.output)
        self.assertNotIn(_PRIVATE_MARKER, logged)
        self.assertIn("category=authentication", logged)
        self.assertIn("category=rate_limit", logged)
        self.assertIn("category=timeout", logged)
        self.assertIn("category=connection", logged)
        self.assertIn("category=api_status", logged)
        self.assertIn("category=invalid_request", logged)
        self.assertIn("category=unknown", logged)
        self.assertIn("http_status=401", logged)
        self.assertIn("http_status=429", logged)
        self.assertIn("http_status=503", logged)

    def test_unknown_provider_or_invalid_status_is_sanitized(self) -> None:
        with self.assertLogs("text_to_sql.provider", level=logging.WARNING):
            error = normalized_provider_error(
                "unexpected-provider-name",
                SimpleNamespace(status_code="401", message=_PRIVATE_MARKER),
                error_category="authentication",
            )

        self.assertEqual(error.error_category, "authentication")
        self.assertIsNone(error.http_status)
        self.assertNotIn(_PRIVATE_MARKER, str(error))
        self.assertIn("unknown", str(error))

    def test_logging_failure_does_not_break_safe_error_creation(self) -> None:
        with patch(
            "text_to_sql.llm.client.logging.getLogger",
            side_effect=RuntimeError(_PRIVATE_MARKER),
        ):
            error = normalized_provider_error(
                "groq",
                SimpleNamespace(status_code=401, message=_PRIVATE_MARKER),
                error_category="authentication",
            )

        self.assertIsInstance(error, LLMProviderError)
        self.assertEqual(error.error_category, "authentication")
        self.assertEqual(error.http_status, 401)
        self.assertNotIn(_PRIVATE_MARKER, str(error))


if __name__ == "__main__":
    unittest.main()

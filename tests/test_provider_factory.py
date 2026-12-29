"""Offline tests for environment-based provider selection."""

import os
import unittest
from unittest.mock import Mock, patch

from text_to_sql.llm.client import LLMConfigurationError
from text_to_sql.llm.provider_factory import provider_from_env


class ProviderFactoryTests(unittest.TestCase):
    def test_defaults_to_existing_openai_provider_when_unset(self) -> None:
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": ""}, clear=False),
            patch("text_to_sql.llm.provider_factory.load_dotenv"),
            patch(
                "text_to_sql.llm.provider_factory.OpenAIProvider.from_env",
                return_value=Mock(),
            ) as openai_from_env,
            patch("text_to_sql.llm.provider_factory.GroqProvider.from_env") as groq_from_env,
        ):
            provider = provider_from_env()

        self.assertIs(provider, openai_from_env.return_value)
        openai_from_env.assert_called_once_with(max_retries=None)
        groq_from_env.assert_not_called()

    def test_selects_openai_when_explicitly_requested(self) -> None:
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "openai"}, clear=False),
            patch("text_to_sql.llm.provider_factory.load_dotenv"),
            patch(
                "text_to_sql.llm.provider_factory.OpenAIProvider.from_env",
                return_value=Mock(),
            ) as openai_from_env,
            patch("text_to_sql.llm.provider_factory.GroqProvider.from_env") as groq_from_env,
        ):
            provider_from_env(max_retries=0)

        openai_from_env.assert_called_once_with(max_retries=0)
        groq_from_env.assert_not_called()

    def test_selects_groq_when_explicitly_requested(self) -> None:
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "groq"}, clear=False),
            patch("text_to_sql.llm.provider_factory.load_dotenv"),
            patch("text_to_sql.llm.provider_factory.GroqProvider.from_env", return_value=Mock()) as groq_from_env,
            patch("text_to_sql.llm.provider_factory.OpenAIProvider.from_env") as openai_from_env,
        ):
            provider_from_env(max_retries=0)

        groq_from_env.assert_called_once_with(max_retries=0)
        openai_from_env.assert_not_called()

    def test_rejects_unknown_provider_without_echoing_value(self) -> None:
        private_value = "unsupported-private-provider-value"
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": private_value}, clear=False),
            patch("text_to_sql.llm.provider_factory.load_dotenv"),
        ):
            with self.assertRaises(LLMConfigurationError) as raised:
                provider_from_env()

        self.assertNotIn(private_value, str(raised.exception))
        self.assertIn("LLM_PROVIDER", str(raised.exception))


if __name__ == "__main__":
    unittest.main()

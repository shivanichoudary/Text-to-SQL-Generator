"""Provider selection for the Text-to-SQL application."""

import os
from typing import Protocol

from dotenv import load_dotenv

from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import LLMConfigurationError, OpenAIProvider
from text_to_sql.llm.groq import GroqProvider


class SQLProvider(Protocol):
    """Interface required by the application and offline evaluation runner."""

    def parse_response(self, *, instructions: str, input_text: str) -> SQLResponse:
        """Return a validated structured response from a provider."""
        ...


def provider_from_env(*, max_retries: int | None = None) -> SQLProvider:
    """Select OpenAI or Groq from LLM_PROVIDER, defaulting to OpenAI."""
    load_dotenv(override=False)
    selected_provider = os.getenv("LLM_PROVIDER", "openai").strip().casefold()
    if not selected_provider:
        selected_provider = "openai"

    if selected_provider == "openai":
        return OpenAIProvider.from_env(max_retries=max_retries)
    if selected_provider == "groq":
        return GroqProvider.from_env(max_retries=max_retries)

    raise LLMConfigurationError(
        "LLM_PROVIDER must be set to either 'openai' or 'groq'."
    )

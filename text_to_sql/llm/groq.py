"""Groq adapter using its OpenAI-compatible Chat Completions endpoint."""

import json
import os
from typing import Any

import openai
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import ValidationError

from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import (
    LLMConfigurationError,
    LLMResponseError,
    normalized_provider_error,
)
from text_to_sql.observability import record_token_usage


GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_STRICT_JSON_SCHEMA_MODELS = frozenset(
    {
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "meta-models/muse-spark-open",
    }
)


class GroqProvider:
    """Generate and validate SQLResponse data using Groq-hosted models."""

    provider_name = "groq"

    def __init__(self, *, client: Any, model: str) -> None:
        self._client = client
        self.model = model

    @classmethod
    def from_env(cls, *, max_retries: int | None = None) -> "GroqProvider":
        """Build the Groq-compatible OpenAI client from local environment config."""
        load_dotenv(override=False)
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        model = os.getenv("GROQ_MODEL", "").strip()

        missing_settings = []
        if not api_key or api_key in {
            "your_groq_api_key",
            "replace_with_groq_api_key",
        }:
            missing_settings.append("GROQ_API_KEY")
        if not model or model in {
            "your_supported_groq_model",
            "replace_with_groq_model_name",
        }:
            missing_settings.append("GROQ_MODEL")
        if missing_settings:
            settings = ", ".join(missing_settings)
            raise LLMConfigurationError(
                f"Missing or incomplete configuration: {settings}."
            )

        client_options: dict[str, object] = {
            "api_key": api_key,
            "base_url": GROQ_BASE_URL,
        }
        if max_retries is not None:
            client_options["max_retries"] = max_retries
        return cls(client=OpenAI(**client_options), model=model)

    def parse_response(self, *, instructions: str, input_text: str) -> SQLResponse:
        """Request JSON, then enforce the exact local SQLResponse contract."""
        response_format = self._response_format()
        try:
            completion = self._client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": input_text},
                ],
                response_format=response_format,
            )
        except openai.AuthenticationError as error:
            raise normalized_provider_error(
                "groq", error, error_category="authentication"
            ) from None
        except openai.PermissionDeniedError as error:
            raise normalized_provider_error(
                "groq", error, error_category="authentication"
            ) from None
        except openai.RateLimitError as error:
            raise normalized_provider_error(
                "groq", error, error_category="rate_limit"
            ) from None
        except openai.APITimeoutError as error:
            raise normalized_provider_error(
                "groq", error, error_category="timeout"
            ) from None
        except openai.APIConnectionError as error:
            raise normalized_provider_error(
                "groq", error, error_category="connection"
            ) from None
        except openai.BadRequestError as error:
            raise normalized_provider_error(
                "groq", error, error_category="invalid_request"
            ) from None
        except openai.UnprocessableEntityError as error:
            raise normalized_provider_error(
                "groq", error, error_category="invalid_request"
            ) from None
        except openai.APIStatusError as error:
            raise normalized_provider_error(
                "groq", error, error_category="api_status"
            ) from None
        except (openai.APIError, openai.OpenAIError) as error:
            raise normalized_provider_error(
                "groq", error, error_category="unknown"
            ) from None

        usage = getattr(completion, "usage", None)
        record_token_usage(
            input_tokens=getattr(usage, "prompt_tokens", None),
            output_tokens=getattr(usage, "completion_tokens", None),
            total_tokens=getattr(usage, "total_tokens", None),
        )

        choices = getattr(completion, "choices", None) or []
        if not choices:
            raise LLMResponseError("The Groq response contained no choices.")

        choice = choices[0]
        message = getattr(choice, "message", None)
        if message is None or getattr(message, "refusal", None):
            raise LLMResponseError("The Groq model did not return a usable response.")
        if getattr(choice, "finish_reason", None) == "length":
            raise LLMResponseError("The Groq response was incomplete.")

        content = getattr(message, "content", None)
        if not isinstance(content, str) or not content.strip():
            raise LLMResponseError("The Groq response contained no JSON content.")

        try:
            response_data = json.loads(content)
            return SQLResponse.model_validate(response_data)
        except (json.JSONDecodeError, TypeError, ValidationError):
            raise LLMResponseError(
                "The Groq response did not match the required response contract."
            ) from None

    def _response_format(self) -> dict[str, object]:
        """Use strict schema mode where documented, JSON-object mode otherwise."""
        if self.model not in GROQ_STRICT_JSON_SCHEMA_MODELS:
            return {"type": "json_object"}

        return {
            "type": "json_schema",
            "json_schema": {
                "name": "sql_response",
                "strict": True,
                "schema": SQLResponse.model_json_schema(),
            },
        }

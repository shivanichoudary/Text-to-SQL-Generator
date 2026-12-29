"""OpenAI Responses API adapter for structured Text-to-SQL responses."""

import logging
import os
from typing import Any, Literal

import openai
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import ValidationError

from text_to_sql.contracts import SQLResponse
from text_to_sql.observability import record_token_usage


class LLMClientError(RuntimeError):
    """Base class for safe, user-facing LLM client errors."""


class LLMConfigurationError(LLMClientError):
    """Raised when required local LLM settings are missing."""


class LLMProviderError(LLMClientError):
    """Safe provider failure with optional normalized diagnostic attributes."""

    def __init__(
        self,
        message: str,
        *,
        error_category: str = "unknown",
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_category = (
            error_category
            if error_category in _PROVIDER_ERROR_CATEGORIES
            else "unknown"
        )
        self.http_status = _safe_http_status(http_status)


class LLMRateLimitError(LLMProviderError):
    """Raised when the provider rate limit is reached."""

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(
            message,
            error_category="rate_limit",
            http_status=http_status,
        )


ProviderErrorCategory = Literal[
    "authentication",
    "rate_limit",
    "timeout",
    "connection",
    "api_status",
    "invalid_request",
    "unknown",
]
_PROVIDER_ERROR_CATEGORIES = frozenset(
    {
        "authentication",
        "rate_limit",
        "timeout",
        "connection",
        "api_status",
        "invalid_request",
        "unknown",
    }
)


def _safe_http_status(value: object) -> int | None:
    """Accept only a numeric HTTP status; reject booleans and arbitrary values."""
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    return None


def normalized_provider_error(
    provider: str,
    error: BaseException,
    *,
    error_category: ProviderErrorCategory,
) -> LLMProviderError:
    """Log and return a provider error using only allowlisted diagnostic fields.

    The SDK exception is deliberately excluded from logs and from the returned
    message. Logging is best-effort so a broken handler cannot affect generation.
    """
    safe_provider = (
        provider
        if isinstance(provider, str) and provider in {"openai", "groq"}
        else "unknown"
    )
    safe_category: ProviderErrorCategory = (
        error_category
        if isinstance(error_category, str)
        and error_category in _PROVIDER_ERROR_CATEGORIES
        else "unknown"
    )  # type: ignore[assignment]
    try:
        status = _safe_http_status(getattr(error, "status_code", None))
    except Exception:
        status = None

    messages = {
        "authentication": f"The {safe_provider} request was not authorized.",
        "rate_limit": f"The {safe_provider} rate limit was reached. Wait and try again.",
        "timeout": f"The {safe_provider} request timed out.",
        "connection": f"Could not connect to the {safe_provider} API.",
        "api_status": f"The {safe_provider} API returned an error.",
        "invalid_request": f"The {safe_provider} rejected the request.",
        "unknown": f"The {safe_provider} request could not be completed.",
    }
    try:
        logging.getLogger("text_to_sql.provider").warning(
            "llm_provider_failure provider=%s category=%s http_status=%s",
            safe_provider,
            safe_category,
            status if status is not None else "unavailable",
        )
    except Exception:
        # Logging is diagnostic only and must never interfere with the response.
        pass

    if safe_category == "rate_limit":
        return LLMRateLimitError(messages[safe_category], http_status=status)
    return LLMProviderError(
        messages[safe_category],
        error_category=safe_category,
        http_status=status,
    )


class LLMResponseError(LLMClientError):
    """Raised when the provider does not return a usable structured response."""


class OpenAIProvider:
    """Thin adapter around the OpenAI Responses API structured parser."""

    provider_name = "openai"

    def __init__(self, *, client: Any, model: str) -> None:
        self._client = client
        self.model = model

    @classmethod
    def from_env(cls, *, max_retries: int | None = None) -> "OpenAIProvider":
        """Build a provider from local environment or a project .env file."""
        load_dotenv(override=False)
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        model = os.getenv("OPENAI_MODEL", "").strip()

        missing_settings = []
        if not api_key or api_key == "replace_with_your_api_key":
            missing_settings.append("OPENAI_API_KEY")
        if not model or model == "replace_with_model_name":
            missing_settings.append("OPENAI_MODEL")
        if missing_settings:
            settings = ", ".join(missing_settings)
            raise LLMConfigurationError(f"Missing or incomplete configuration: {settings}.")

        client_options: dict[str, object] = {"api_key": api_key}
        if max_retries is not None:
            client_options["max_retries"] = max_retries
        return cls(client=OpenAI(**client_options), model=model)

    def parse_response(self, *, instructions: str, input_text: str) -> SQLResponse:
        """Request a SQLResponse-shaped result and validate it locally."""
        try:
            response = self._client.responses.parse(
                model=self.model,
                input=[
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": input_text},
                ],
                text_format=SQLResponse,
            )
        except openai.AuthenticationError as error:
            raise normalized_provider_error(
                "openai", error, error_category="authentication"
            ) from None
        except openai.PermissionDeniedError as error:
            raise normalized_provider_error(
                "openai", error, error_category="authentication"
            ) from None
        except openai.RateLimitError as error:
            raise normalized_provider_error(
                "openai", error, error_category="rate_limit"
            ) from None
        except openai.APITimeoutError as error:
            raise normalized_provider_error(
                "openai", error, error_category="timeout"
            ) from None
        except openai.APIConnectionError as error:
            raise normalized_provider_error(
                "openai", error, error_category="connection"
            ) from None
        except openai.BadRequestError as error:
            raise normalized_provider_error(
                "openai", error, error_category="invalid_request"
            ) from None
        except openai.UnprocessableEntityError as error:
            raise normalized_provider_error(
                "openai", error, error_category="invalid_request"
            ) from None
        except openai.APIStatusError as error:
            raise normalized_provider_error(
                "openai", error, error_category="api_status"
            ) from None
        except (openai.APIError, openai.OpenAIError) as error:
            raise normalized_provider_error(
                "openai", error, error_category="unknown"
            ) from None

        usage = getattr(response, "usage", None)
        record_token_usage(
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            total_tokens=getattr(usage, "total_tokens", None),
        )

        if getattr(response, "status", None) == "incomplete":
            raise LLMResponseError("The OpenAI response was incomplete.")
        if self._contains_refusal(response):
            raise LLMResponseError("The OpenAI model refused the request.")

        parsed_response = getattr(response, "output_parsed", None)
        if parsed_response is None:
            raise LLMResponseError("The OpenAI response contained no parsed result.")

        try:
            model_data = (
                parsed_response.model_dump()
                if isinstance(parsed_response, SQLResponse)
                else parsed_response
            )
            return SQLResponse.model_validate(model_data)
        except (ValidationError, TypeError):
            raise LLMResponseError(
                "The OpenAI response did not match the required response contract."
            ) from None

    @staticmethod
    def _contains_refusal(response: Any) -> bool:
        """Check refusal markers without returning provider refusal text."""
        for output_item in getattr(response, "output", ()) or ():
            if getattr(output_item, "type", None) == "refusal":
                return True
            for content_item in getattr(output_item, "content", ()) or ():
                if getattr(content_item, "type", None) == "refusal":
                    return True
        return False

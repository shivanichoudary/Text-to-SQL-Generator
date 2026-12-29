"""Privacy-conscious, failure-isolated Langfuse instrumentation helpers."""

from __future__ import annotations

import json
import os
import sys
import uuid
from contextlib import contextmanager
from contextvars import ContextVar, Token
from functools import lru_cache
from time import perf_counter
from typing import Any, Iterator

from dotenv import load_dotenv


_LANGFUSE_PLACEHOLDERS = {
    "your_langfuse_public_key",
    "your_langfuse_secret_key",
    "replace_with_langfuse_public_key",
    "replace_with_langfuse_secret_key",
}
_ACTIVE_GENERATION: ContextVar[SafeObservation | None] = ContextVar(
    "active_langfuse_generation",
    default=None,
)


class SafeObservation:
    """Small wrapper that prevents telemetry SDK errors from escaping."""

    def __init__(self, observation: Any | None = None) -> None:
        self._observation = observation
        self._failure_category: str | None = None

    @property
    def trace_id(self) -> str | None:
        if self._observation is None:
            return None
        try:
            value = getattr(self._observation, "trace_id", None)
        except Exception:
            return None
        return value if isinstance(value, str) and value else None

    def update(self, **attributes: Any) -> None:
        if self._observation is None:
            return
        try:
            self._observation.update(**attributes)
        except Exception:
            # Telemetry is best-effort and must not affect application behavior.
            return

    def fail(self, category: str) -> None:
        """Record a controlled category without exception or user data."""
        if self._failure_category is not None:
            return
        self._failure_category = category
        self.update(
            level="ERROR",
            status_message=category,
            output={"status": "failure", "error_category": category},
        )


class Observability:
    """Optional Langfuse client with safe current-observation context managers."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @contextmanager
    def observation(
        self,
        *,
        name: str,
        as_type: str = "span",
        model: str | None = None,
        metadata: dict[str, Any] | None = None,
        input: dict[str, Any] | None = None,
    ) -> Iterator[SafeObservation]:
        """Yield a safe observation; SDK failures leave the caller unaffected."""
        if self._client is None:
            yield SafeObservation()
            return

        attributes: dict[str, Any] = {
            "name": name,
            "as_type": as_type,
        }
        if model:
            attributes["model"] = model
        if metadata:
            attributes["metadata"] = metadata
        if input:
            attributes["input"] = input

        try:
            context = self._client.start_as_current_observation(**attributes)
            raw_observation = context.__enter__()
        except Exception:
            yield SafeObservation()
            return

        observation = SafeObservation(raw_observation)
        try:
            yield observation
        except BaseException:
            # Do not pass raw exceptions to Langfuse: their messages may contain
            # schema identifiers, SQL, or provider details. Callers record only
            # a safe category through `fail()` before re-raising.
            observation.fail("observation_error")
            try:
                context.__exit__(None, None, None)
            except Exception:
                pass
            raise
        else:
            try:
                context.__exit__(None, None, None)
            except Exception:
                pass

    @contextmanager
    def generation(
        self,
        *,
        provider: str,
        model: str | None,
    ) -> Iterator[SafeObservation]:
        """Create a generation and expose it to token-usage reporting helpers."""
        with self.observation(
            name="llm_generation",
            as_type="generation",
            model=model,
            metadata={"provider": provider},
        ) as observation:
            token: Token[SafeObservation | None] = _ACTIVE_GENERATION.set(observation)
            try:
                yield observation
            finally:
                _ACTIVE_GENERATION.reset(token)

    def current_trace_id(self, observation: SafeObservation) -> str | None:
        """Read the SDK trace identifier without exposing it to the UI/logs."""
        if observation.trace_id:
            return observation.trace_id
        if self._client is None:
            return None
        try:
            value = self._client.get_current_trace_id()
        except Exception:
            return None
        return value if isinstance(value, str) and value else None


class RequestObservation:
    """Per-request status, timing, and trace metadata for the root observation."""

    def __init__(
        self,
        telemetry: Observability,
        root: SafeObservation,
        trace_id: str | None,
        request_id: str | None = None,
    ) -> None:
        self.telemetry = telemetry
        self.root = root
        self.trace_id = trace_id
        self.request_id = request_id or uuid.uuid4().hex
        self.failure_category: str | None = None
        self.guardrail_status = "PASSED"
        self.guardrail_code: str | None = None
        self.cache_status = "DISABLED"
        self.provider_error_category: str | None = None
        self.provider_http_status: int | None = None
        self.provider_name: str | None = None
        self.model_name: str | None = None
        self.response_source = "none"
        self.pydantic_validation = "not_run"
        self.sqlglot_validation = "not_run"
        self.schema_validation = "not_run"

    def stage(self, name: str) -> Any:
        return self.telemetry.observation(name=name)

    def generation(self, *, provider: str, model: str | None) -> Any:
        return self.telemetry.generation(provider=provider, model=model)

    def fail(self, category: str) -> None:
        self.failure_category = category

    def set_guardrail_status(self, status: str, code: str | None = None) -> None:
        self.guardrail_status = status
        self.guardrail_code = code

    def set_cache_status(self, status: str) -> None:
        self.cache_status = status

    def set_provider(self, provider_name: str, model_name: str | None) -> None:
        self.provider_name = provider_name
        self.model_name = model_name

    def set_response_source(self, source: str) -> None:
        if source in {"live_provider", "cache"}:
            self.response_source = source

    def set_validation_outcome(self, name: str, outcome: str) -> None:
        if name not in {
            "pydantic_validation",
            "sqlglot_validation",
            "schema_validation",
        }:
            return
        if outcome not in {"not_run", "not_applicable", "passed", "failed"}:
            return
        setattr(self, name, outcome)

    def set_provider_diagnostic(
        self,
        *,
        error_category: str,
        http_status: int | None,
    ) -> None:
        """Store only normalized category and numeric status for safe telemetry."""
        allowed_categories = {
            "authentication",
            "rate_limit",
            "timeout",
            "connection",
            "api_status",
            "invalid_request",
            "unknown",
        }
        self.provider_error_category = (
            error_category
            if isinstance(error_category, str) and error_category in allowed_categories
            else "unknown"
        )
        self.provider_http_status = (
            http_status
            if isinstance(http_status, int)
            and not isinstance(http_status, bool)
            and 100 <= http_status <= 599
            else None
        )

    def finish(self, *, status: str, started_at: float) -> None:
        elapsed_ms = round((perf_counter() - started_at) * 1000, 3)
        metadata: dict[str, Any] = {"execution_ms": elapsed_ms}
        metadata["request_id"] = self.request_id
        if self.trace_id:
            metadata["trace_id"] = self.trace_id
        if self.failure_category:
            metadata["failure_category"] = self.failure_category
        metadata["guardrail_status"] = self.guardrail_status
        metadata["cache_status"] = self.cache_status
        metadata["response_source"] = self.response_source
        metadata["pydantic_validation"] = self.pydantic_validation
        metadata["sqlglot_validation"] = self.sqlglot_validation
        metadata["schema_validation"] = self.schema_validation
        if self.provider_name:
            metadata["provider_name"] = self.provider_name
        if self.model_name:
            metadata["model_name"] = self.model_name
        if self.guardrail_code:
            metadata["guardrail_code"] = self.guardrail_code
        if self.provider_error_category:
            metadata["provider_error_category"] = self.provider_error_category
        if self.provider_http_status is not None:
            metadata["provider_http_status"] = self.provider_http_status
        if status == "error":
            self.root.fail(self.failure_category or "pipeline_error")
        self.root.update(
            metadata=metadata,
            output={
                "status": status,
                "failure_category": self.failure_category,
                "guardrail_status": self.guardrail_status,
                "cache_status": self.cache_status,
                "sql_generated": status == "success",
                "response_fields": [
                    "sql_query",
                    "explanation",
                    "tables_used",
                    "conditions_applied",
                ],
            },
        )
        diagnostic = {
            "request_id": self.request_id,
            "provider_name": self.provider_name,
            "model_name": self.model_name,
            "response_source": self.response_source,
            "cache_status": self.cache_status,
            "request_status": status,
            "pydantic_validation": self.pydantic_validation,
            "sqlglot_validation": self.sqlglot_validation,
            "schema_validation": self.schema_validation,
            "guardrail_outcome": self.guardrail_status,
        }
        try:
            _emit_local_request_diagnostic(diagnostic)
        except Exception:
            # Local diagnostics are best-effort and must not affect responses.
            pass


def _emit_local_request_diagnostic(diagnostic: dict[str, Any]) -> None:
    """Write the allowlisted diagnostic directly to the app process terminal."""
    serialized = json.dumps(diagnostic, sort_keys=True, separators=(",", ":"))
    sys.stderr.write(f"text_to_sql_request_diagnostic {serialized}\n")
    sys.stderr.flush()


def create_observability() -> Observability:
    """Create an enabled client only when both local Langfuse keys are set.

    `LANGFUSE_HOST` is mapped to the supported SDK's `base_url` argument. The
    SDK's `host` constructor argument is deprecated, so it is intentionally not
    used. All initialization failures disable telemetry without failing a request.
    """
    try:
        load_dotenv(override=False)
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        if (
            not public_key
            or not secret_key
            or public_key.casefold() in _LANGFUSE_PLACEHOLDERS
            or secret_key.casefold() in _LANGFUSE_PLACEHOLDERS
        ):
            return Observability()

        host = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com").strip()
        if not host:
            host = "https://cloud.langfuse.com"

        client = _get_langfuse_client(public_key, secret_key, host)
        return Observability(client)
    except Exception:
        return Observability()


@lru_cache(maxsize=1)
def _get_langfuse_client(public_key: str, secret_key: str, base_url: str) -> Any:
    """Reuse one SDK client and its background exporter across app requests."""
    from langfuse import Langfuse

    return Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=base_url,
    )


def record_token_usage(
    *,
    input_tokens: Any = None,
    output_tokens: Any = None,
    total_tokens: Any = None,
) -> None:
    """Attach provider token counts when present; never estimate missing usage."""
    observation = _ACTIVE_GENERATION.get()
    if observation is None:
        return

    raw_counts = {
        "input": input_tokens,
        "output": output_tokens,
        "total": total_tokens,
    }
    usage = {
        name: value
        for name, value in raw_counts.items()
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
    }
    if usage:
        observation.update(usage_details=usage)

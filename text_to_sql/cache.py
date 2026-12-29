"""Optional, privacy-conscious Redis caching for validated SQL responses."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any, Literal, Protocol

from dotenv import load_dotenv
from pydantic import ValidationError

from text_to_sql.contracts import SQLResponse
from text_to_sql.schema import DatabaseSchema


DEFAULT_REDIS_CACHE_TTL = 3600
CACHE_KEY_VERSION = "sql-response-v1"
APPLICATION_CACHE_VERSION = "phase4-v1"
_REDIS_URL_PLACEHOLDERS = {
    "your_redis_url",
    "replace_with_redis_url",
    "redis_url_here",
}


@dataclass(frozen=True)
class CacheLookup:
    response: SQLResponse | None
    status: Literal["hit", "miss", "disabled", "unavailable", "invalid"]


class SQLResponseCache(Protocol):
    """Interface consumed by the application pipeline."""

    def get(self, key: str) -> CacheLookup: ...

    def set(self, key: str, response: SQLResponse) -> str: ...

    def delete(self, key: str) -> None: ...


class DisabledSQLResponseCache:
    """No-op cache used when Redis is not configured or cannot initialize."""

    def get(self, key: str) -> CacheLookup:
        return CacheLookup(response=None, status="disabled")

    def set(self, key: str, response: SQLResponse) -> str:
        return "disabled"

    def delete(self, key: str) -> None:
        return


class RedisSQLResponseCache:
    """Redis adapter that treats connection and serialization errors as misses."""

    def __init__(self, client: Any, *, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            raise ValueError("Redis cache TTL must be positive")
        self._client = client
        self.ttl_seconds = ttl_seconds

    def get(self, key: str) -> CacheLookup:
        try:
            cached = self._client.get(key)
        except Exception:
            return CacheLookup(response=None, status="unavailable")

        if cached is None:
            return CacheLookup(response=None, status="miss")

        try:
            if isinstance(cached, bytes):
                cached = cached.decode("utf-8")
            response = SQLResponse.model_validate_json(cached)
            if not response.sql_query.strip():
                raise ValueError("cached SQL response is a safe failure")
            return CacheLookup(response=response, status="hit")
        except (UnicodeDecodeError, ValidationError, TypeError, ValueError):
            self.delete(key)
            return CacheLookup(response=None, status="invalid")
        except Exception:
            self.delete(key)
            return CacheLookup(response=None, status="invalid")

    def set(self, key: str, response: SQLResponse) -> str:
        if not isinstance(response, SQLResponse) or not response.sql_query.strip():
            return "skipped"
        try:
            payload = response.model_dump_json()
            self._client.setex(key, self.ttl_seconds, payload)
            return "stored"
        except Exception:
            return "unavailable"

    def delete(self, key: str) -> None:
        try:
            self._client.delete(key)
        except Exception:
            return


def build_cache_key(
    *,
    schema: DatabaseSchema,
    question: str,
    provider: str,
    model: str | None,
    prompt_version: str,
    application_version: str = APPLICATION_CACHE_VERSION,
) -> str:
    """Build a stable key without placing request content in Redis key names.

    Parsed schema structures canonicalize insignificant DDL whitespace. The
    question is only stripped at its boundaries; case and internal whitespace
    remain intact so meaningfully different input is never merged by a heuristic.
    Table and column order is preserved because it can affect `SELECT *` output.
    """
    payload = {
        "cache_key_version": CACHE_KEY_VERSION,
        "application_version": application_version,
        "prompt_version": prompt_version,
        "schema": asdict(schema),
        "question": question.strip(),
        "provider": provider,
        "model": model,
    }
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"text-to-sql:{CACHE_KEY_VERSION}:{digest}"


def cache_from_env() -> SQLResponseCache:
    """Return a configured Redis cache or a no-op cache without raising errors."""
    try:
        load_dotenv(override=False)
        redis_url = os.getenv("REDIS_URL", "").strip()
        if not redis_url or redis_url.casefold() in _REDIS_URL_PLACEHOLDERS:
            return DisabledSQLResponseCache()

        raw_ttl = os.getenv("REDIS_CACHE_TTL", str(DEFAULT_REDIS_CACHE_TTL)).strip()
        try:
            ttl_seconds = int(raw_ttl)
        except (TypeError, ValueError):
            return DisabledSQLResponseCache()
        if ttl_seconds <= 0:
            return DisabledSQLResponseCache()

        client = _redis_client(redis_url)
        return RedisSQLResponseCache(client, ttl_seconds=ttl_seconds)
    except Exception:
        return DisabledSQLResponseCache()


@lru_cache(maxsize=1)
def _redis_client(redis_url: str) -> Any:
    """Reuse the process-wide Redis connection pool for the configured URL."""
    from redis import Redis

    return Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
        retry_on_timeout=False,
    )

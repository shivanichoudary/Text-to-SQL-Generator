"""Offline tests for Redis cache behavior and SQL pipeline integration."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from text_to_sql.application import generate_sql
from text_to_sql.cache import (
    DisabledSQLResponseCache,
    RedisSQLResponseCache,
    build_cache_key,
    cache_from_env,
)
from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import LLMProviderError
from text_to_sql.observability import Observability
from text_to_sql.schema import parse_schema


SCHEMA = "Table users(id, age: INTEGER)"
QUESTION = "Show users older than 25."


def valid_response() -> SQLResponse:
    return SQLResponse(
        sql_query="SELECT * FROM users WHERE age > 25;",
        explanation="Returns users older than 25.",
        tables_used=["users"],
        conditions_applied=["age > 25"],
    )


def provider_for(response: SQLResponse) -> Mock:
    provider = Mock()
    provider.provider_name = "test-provider"
    provider.model = "test-model"
    provider.parse_response.return_value = response
    return provider


class RedisCacheTests(unittest.TestCase):
    def test_cache_miss_runs_provider_and_stores_only_successful_response(self) -> None:
        redis_client = Mock()
        redis_client.get.return_value = None
        cache = RedisSQLResponseCache(redis_client, ttl_seconds=900)
        provider = provider_for(valid_response())

        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch("text_to_sql.application.cache_from_env", return_value=cache),
        ):
            response = generate_sql(SCHEMA, QUESTION, provider=provider)

        self.assertEqual(response, valid_response())
        provider.parse_response.assert_called_once()
        redis_client.setex.assert_called_once()
        key, ttl, serialized = redis_client.setex.call_args.args
        self.assertTrue(key.startswith("text-to-sql:sql-response-v1:"))
        self.assertEqual(ttl, 900)
        self.assertEqual(SQLResponse.model_validate_json(serialized), response)

    def test_cache_hit_returns_complete_response_without_calling_provider(self) -> None:
        expected = valid_response()
        redis_client = Mock()
        redis_client.get.return_value = expected.model_dump_json()
        cache = RedisSQLResponseCache(redis_client, ttl_seconds=900)
        provider = provider_for(expected)

        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch("text_to_sql.application.cache_from_env", return_value=cache),
        ):
            response = generate_sql(SCHEMA, QUESTION, provider=provider)

        self.assertEqual(response, expected)
        self.assertEqual(
            list(response.model_dump()),
            ["sql_query", "explanation", "tables_used", "conditions_applied"],
        )
        provider.parse_response.assert_not_called()
        redis_client.setex.assert_not_called()

    def test_schema_question_provider_model_and_version_change_cache_key(self) -> None:
        schema = parse_schema(SCHEMA)
        baseline = build_cache_key(
            schema=schema,
            question=QUESTION,
            provider="openai",
            model="model-a",
            prompt_version="stage11-v1",
        )
        variants = (
            build_cache_key(
                schema=parse_schema("Table users(id, age: INTEGER, city: TEXT)"),
                question=QUESTION,
                provider="openai",
                model="model-a",
                prompt_version="stage11-v1",
            ),
            build_cache_key(
                schema=schema,
                question="Show users younger than 25.",
                provider="openai",
                model="model-a",
                prompt_version="stage11-v1",
            ),
            build_cache_key(
                schema=schema,
                question=QUESTION,
                provider="groq",
                model="model-a",
                prompt_version="stage11-v1",
            ),
            build_cache_key(
                schema=schema,
                question=QUESTION,
                provider="openai",
                model="model-b",
                prompt_version="stage11-v1",
            ),
            build_cache_key(
                schema=schema,
                question=QUESTION,
                provider="openai",
                model="model-a",
                prompt_version="stage12-v1",
            ),
        )

        self.assertEqual(len(set((baseline, *variants))), 6)
        self.assertNotIn("users", baseline)
        self.assertNotIn("older than", baseline)

    def test_equivalent_schema_whitespace_and_question_outer_space_normalize(self) -> None:
        schema_a = parse_schema("Table users(id, age: INTEGER)")
        schema_b = parse_schema("\n Table users ( id, age: INTEGER ) \n")
        first = build_cache_key(
            schema=schema_a,
            question=QUESTION,
            provider="openai",
            model="model-a",
            prompt_version="stage11-v1",
        )
        second = build_cache_key(
            schema=schema_b,
            question=f"  {QUESTION}  ",
            provider="openai",
            model="model-a",
            prompt_version="stage11-v1",
        )

        self.assertEqual(first, second)

    def test_ttl_configuration_and_missing_configuration(self) -> None:
        redis_client = Mock()
        with (
            patch("text_to_sql.cache.load_dotenv"),
            patch.dict(
                os.environ,
                {"REDIS_URL": "redis://localhost:6379/0", "REDIS_CACHE_TTL": "1234"},
            ),
            patch("text_to_sql.cache._redis_client", return_value=redis_client) as factory,
        ):
            configured = cache_from_env()

        self.assertIsInstance(configured, RedisSQLResponseCache)
        self.assertEqual(configured.ttl_seconds, 1234)
        factory.assert_called_once_with("redis://localhost:6379/0")

        with (
            patch("text_to_sql.cache.load_dotenv"),
            patch.dict(os.environ, {"REDIS_URL": "", "REDIS_CACHE_TTL": "3600"}),
        ):
            disabled = cache_from_env()
        self.assertIsInstance(disabled, DisabledSQLResponseCache)

    def test_invalid_ttl_disables_cache_without_creating_redis_client(self) -> None:
        with (
            patch("text_to_sql.cache.load_dotenv"),
            patch.dict(
                os.environ,
                {"REDIS_URL": "redis://localhost:6379/0", "REDIS_CACHE_TTL": "-1"},
            ),
            patch("text_to_sql.cache._redis_client") as factory,
        ):
            cache = cache_from_env()

        self.assertIsInstance(cache, DisabledSQLResponseCache)
        factory.assert_not_called()

    def test_redis_client_initialization_failure_disables_cache(self) -> None:
        with (
            patch("text_to_sql.cache.load_dotenv"),
            patch.dict(
                os.environ,
                {"REDIS_URL": "redis://localhost:6379/0", "REDIS_CACHE_TTL": "600"},
            ),
            patch(
                "text_to_sql.cache._redis_client",
                side_effect=OSError("private connection detail"),
            ),
        ):
            cache = cache_from_env()

        self.assertIsInstance(cache, DisabledSQLResponseCache)

    def test_serialization_deserialization_and_corrupt_entry_handling(self) -> None:
        response = valid_response()
        redis_client = Mock()
        redis_client.get.return_value = response.model_dump_json().encode("utf-8")
        cache = RedisSQLResponseCache(redis_client, ttl_seconds=600)
        key = "opaque-key"

        self.assertEqual(cache.set(key, response), "stored")
        stored_payload = redis_client.setex.call_args.args[2]
        self.assertEqual(SQLResponse.model_validate_json(stored_payload), response)
        lookup = cache.get(key)
        self.assertEqual(lookup.status, "hit")
        self.assertEqual(lookup.response, response)

        redis_client.get.return_value = "{malformed"
        corrupt = cache.get(key)
        self.assertEqual(corrupt.status, "invalid")
        redis_client.delete.assert_called_with(key)

    def test_safe_failures_and_invalid_sql_are_not_stored(self) -> None:
        redis_client = Mock()
        cache = RedisSQLResponseCache(redis_client, ttl_seconds=600)
        provider = provider_for(
            SQLResponse(
                sql_query="",
                explanation="The recent time range needs clarification.",
                tables_used=[],
                conditions_applied=[],
            )
        )

        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch("text_to_sql.application.cache_from_env", return_value=cache),
        ):
            safe_failure = generate_sql(SCHEMA, "Show recent users", provider=provider)
            provider.parse_response.return_value = SQLResponse(
                sql_query="SELECT email FROM users;",
                explanation="Returns user email addresses.",
                tables_used=["users"],
                conditions_applied=[],
            )
            invalid = generate_sql(SCHEMA, "Show user emails", provider=provider)

        self.assertEqual(safe_failure.sql_query, "")
        self.assertEqual(invalid.sql_query, "")
        redis_client.setex.assert_not_called()

    def test_provider_errors_are_not_stored(self) -> None:
        redis_client = Mock()
        redis_client.get.return_value = None
        cache = RedisSQLResponseCache(redis_client, ttl_seconds=600)
        provider = provider_for(valid_response())
        provider.parse_response.side_effect = LLMProviderError("private provider detail")

        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch("text_to_sql.application.cache_from_env", return_value=cache),
        ):
            response = generate_sql(SCHEMA, QUESTION, provider=provider)

        self.assertEqual(response.sql_query, "")
        redis_client.setex.assert_not_called()

    def test_invalid_cached_sql_is_evicted_before_provider_fallback(self) -> None:
        redis_client = Mock()
        redis_client.get.return_value = SQLResponse(
            sql_query="DELETE FROM users;",
            explanation="Cached candidate.",
            tables_used=["users"],
            conditions_applied=[],
        ).model_dump_json()
        cache = RedisSQLResponseCache(redis_client, ttl_seconds=600)
        provider = provider_for(valid_response())

        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch("text_to_sql.application.cache_from_env", return_value=cache),
        ):
            response = generate_sql(SCHEMA, QUESTION, provider=provider)

        self.assertEqual(response, valid_response())
        redis_client.delete.assert_called_once()
        provider.parse_response.assert_called_once()
        redis_client.setex.assert_called_once()

    def test_redis_read_and_write_failures_do_not_interrupt_generation(self) -> None:
        redis_client = Mock()
        redis_client.get.side_effect = OSError("private redis connection details")
        redis_client.setex.side_effect = OSError("private redis write details")
        cache = RedisSQLResponseCache(redis_client, ttl_seconds=600)
        provider = provider_for(valid_response())

        with (
            patch("text_to_sql.application.create_observability", return_value=Observability()),
            patch("text_to_sql.application.cache_from_env", return_value=cache),
        ):
            response = generate_sql(SCHEMA, QUESTION, provider=provider)

        self.assertEqual(response, valid_response())
        provider.parse_response.assert_called_once()
        redis_client.get.assert_called_once()
        redis_client.setex.assert_called_once()
        self.assertNotIn("private redis", response.explanation)

    def test_redis_client_is_reused_for_the_same_url(self) -> None:
        redis_client = Mock()
        from_url = Mock(return_value=redis_client)
        redis_module = SimpleNamespace(
            Redis=SimpleNamespace(from_url=from_url)
        )
        with (
            patch("text_to_sql.cache.load_dotenv"),
            patch.dict(
                os.environ,
                {"REDIS_URL": "redis://cache.test/0", "REDIS_CACHE_TTL": "600"},
            ),
            patch.dict(sys.modules, {"redis": redis_module}),
        ):
            from text_to_sql.cache import _redis_client

            _redis_client.cache_clear()
            first = cache_from_env()
            second = cache_from_env()
            _redis_client.cache_clear()

        self.assertIsInstance(first, RedisSQLResponseCache)
        self.assertIsInstance(second, RedisSQLResponseCache)
        from_url.assert_called_once()


if __name__ == "__main__":
    unittest.main()

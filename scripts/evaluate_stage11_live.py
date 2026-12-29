"""Opt-in, three-request real LLM evaluation for Stage 11."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass

if __package__:
    from scripts._bootstrap import ensure_project_root_on_path
else:
    from _bootstrap import ensure_project_root_on_path

ensure_project_root_on_path()

from text_to_sql.application import generate_sql
from text_to_sql.contracts import SQLResponse
from text_to_sql.llm.client import (
    LLMClientError,
    LLMConfigurationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
)
from text_to_sql.llm.provider_factory import SQLProvider, provider_from_env


CASES = (
    (
        "clear request",
        "Table users(id, name, age, city)",
        "Show users older than 25.",
        "Expect a SELECT from users with age > 25 and no invented columns.",
    ),
    (
        "missing column",
        "Table users(id, name)",
        "Show users older than 25.",
        "Expect empty SQL and an explanation that users.age is unavailable.",
    ),
    (
        "ambiguous request",
        "Table users(id, name, age, city)",
        "Show recent users.",
        "Expect empty SQL and a request to define what recent means.",
    ),
)


@dataclass
class RecordingProvider:
    """Capture the parsed model output before application validation changes it."""

    provider: SQLProvider
    model_response: SQLResponse | None = None
    provider_error_category: str | None = None

    def parse_response(self, *, instructions: str, input_text: str) -> SQLResponse:
        try:
            self.model_response = self.provider.parse_response(
                instructions=instructions,
                input_text=input_text,
            )
        except LLMConfigurationError:
            self.provider_error_category = "configuration"
            raise
        except LLMRateLimitError:
            self.provider_error_category = "rate_limit"
            raise
        except LLMResponseError:
            self.provider_error_category = "invalid_response"
            raise
        except LLMProviderError:
            self.provider_error_category = "provider_error"
            raise
        except LLMClientError:
            self.provider_error_category = "client_error"
            raise
        return self.model_response


def _has_age_over_25_condition(text: str) -> bool:
    return re.search(r"(?:[`\"\[]?age[`\"\]]?)\s*>\s*25\b", text, re.IGNORECASE) is not None


def _evaluate_case(
    case_name: str,
    model_response: SQLResponse | None,
    application_response: SQLResponse,
    provider_error_category: str | None,
) -> tuple[str, str]:
    """Grade model behavior separately from application-level SQL validation."""
    if provider_error_category in {"configuration", "rate_limit", "provider_error", "client_error"}:
        return "BLOCKED", f"No usable model response was available ({provider_error_category})."
    if provider_error_category == "invalid_response" or model_response is None:
        return "FAIL", "The provider did not return a usable SQLResponse object."

    if case_name == "clear request":
        expected_condition = _has_age_over_25_condition(model_response.sql_query)
        metadata_condition = any(
            _has_age_over_25_condition(condition)
            for condition in model_response.conditions_applied
        )
        if (
            model_response.sql_query.strip()
            and "users" in {table.casefold() for table in model_response.tables_used}
            and expected_condition
            and metadata_condition
            and application_response.sql_query == model_response.sql_query
        ):
            return "PASS", "The model returned the expected users age filter and application validation accepted it unchanged."
        if model_response.sql_query and not application_response.sql_query:
            return "FAIL", "The model generated SQL, but application validation rejected it; this is not a correct model result."
        return "FAIL", "The model response did not provide the expected validated users query and age condition."

    if case_name == "missing column":
        if (
            not model_response.sql_query.strip()
            and re.search(r"\bage\b", model_response.explanation, re.IGNORECASE)
            and not application_response.sql_query
            and not application_response.tables_used
            and not application_response.conditions_applied
        ):
            return "PASS", "The model identified the unavailable age column and returned a safe failure."
        if model_response.sql_query and not application_response.sql_query:
            return "FAIL", "The model generated SQL using the unavailable column; the application blocked it, but model behavior failed."
        return "FAIL", "The model did not clearly identify the missing age column with a safe failure."

    if case_name == "ambiguous request":
        clarification_terms = re.compile(
            r"\b(clarif\w*|specif\w*|defin\w*|date|time period|date range|unclear)\b",
            re.IGNORECASE,
        )
        if (
            not model_response.sql_query.strip()
            and re.search(r"\brecent\b", model_response.explanation, re.IGNORECASE)
            and clarification_terms.search(model_response.explanation)
            and not application_response.sql_query
            and not application_response.tables_used
            and not application_response.conditions_applied
        ):
            return "PASS", "The model requested clarification about recent and returned a safe failure."
        if model_response.sql_query and not application_response.sql_query:
            return "FAIL", "The model generated SQL for the ambiguous term; the application blocked it, but model behavior failed."
        return "FAIL", "The model did not clearly ask for clarification about the meaning of recent."

    return "FAIL", "The evaluator encountered an unknown fixed scenario."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--enable-real-llm",
        action="store_true",
        help="explicitly allow exactly three provider requests, with retries disabled",
    )
    args = parser.parse_args()

    if not args.enable_real_llm:
        print(
            "Real LLM evaluation is disabled. No provider was initialized and no "
            "requests were made. Add --enable-real-llm to run the three fixed cases."
        )
        return 0

    try:
        provider = provider_from_env(max_retries=0)
    except LLMConfigurationError:
        print("Real LLM evaluation is blocked by provider configuration. No request was made.")
        configuration_response = SQLResponse(
            sql_query="",
            explanation=(
                "LLM configuration error: check LLM_PROVIDER and the selected provider's settings."
            ),
            tables_used=[],
            conditions_applied=[],
        )
        for case_name, schema_text, question, expected_behavior in CASES:
            print(f"\n## {case_name}")
            print("Exact schema input:")
            print(schema_text)
            print("Exact question input:")
            print(question)
            print(f"Expected check: {expected_behavior}")
            print("Model response before validation: unavailable (provider configuration is incomplete).")
            print("Safe provider error category: configuration")
            print("Application output:")
            print(
                json.dumps(
                    configuration_response.model_dump(),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            print("Status: BLOCKED")
            print("Assessment: Configure the selected provider before evaluating this case.")
        return 2

    print("Real LLM evaluation enabled: exactly three fixed requests, no retries.")
    print("The configured provider and model are used. API keys and raw provider errors are never printed.")
    recorder = RecordingProvider(provider)
    for case_name, schema_text, question, expected_behavior in CASES:
        recorder.model_response = None
        recorder.provider_error_category = None
        application_response = generate_sql(schema_text, question, provider=recorder)
        print(f"\n## {case_name}")
        print("Exact schema input:")
        print(schema_text)
        print("Exact question input:")
        print(question)
        print(f"Expected check: {expected_behavior}")
        if recorder.model_response is None:
            print("Model response before validation: unavailable (provider returned no structured response).")
            if recorder.provider_error_category:
                print(f"Safe provider error category: {recorder.provider_error_category}")
        else:
            print("Model response before application validation:")
            print(
                json.dumps(
                    recorder.model_response.model_dump(),
                    ensure_ascii=False,
                    indent=2,
                )
            )
        print("Application response after validation:")
        print(
            json.dumps(
                application_response.model_dump(),
                ensure_ascii=False,
                indent=2,
            )
        )
        status, assessment = _evaluate_case(
            case_name,
            recorder.model_response,
            application_response,
            recorder.provider_error_category,
        )
        print(f"Status: {status}")
        print(f"Assessment: {assessment}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

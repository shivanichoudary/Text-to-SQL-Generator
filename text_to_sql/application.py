"""Application orchestration for schema-grounded SQL generation."""

import json
from time import perf_counter

from pydantic import ValidationError
from sqlglot import exp

from text_to_sql.cache import (
    APPLICATION_CACHE_VERSION,
    build_cache_key,
    cache_from_env,
)
from text_to_sql.contracts import SQLResponse
from text_to_sql.guardrails import (
    PipelineMetadata,
    begin_pipeline_metadata,
    validate_input_guardrails,
)
from text_to_sql.llm.client import (
    LLMClientError,
    LLMConfigurationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
)
from text_to_sql.llm.provider_factory import SQLProvider, provider_from_env
from text_to_sql.observability import RequestObservation, create_observability
from text_to_sql.prompting.template import PROMPT_VERSION, build_prompt
from text_to_sql.schema import DatabaseSchema, SchemaParseError, parse_schema
from text_to_sql.validation.result import SQLValidationError
from text_to_sql.validation.relationships import validate_join_relationships
from text_to_sql.validation.schema_references import validate_schema_references
from text_to_sql.validation.sql_syntax import validate_sql_syntax


def _safe_failure(explanation: str) -> SQLResponse:
    """Build a response with the required empty-query failure shape."""
    return SQLResponse(
        sql_query="",
        explanation=explanation,
        tables_used=[],
        conditions_applied=[],
    )


def _llm_failure(error: LLMClientError) -> SQLResponse:
    """Convert a known LLM error to a safe message without provider details."""
    if isinstance(error, LLMConfigurationError):
        explanation = (
            "LLM configuration error: check LLM_PROVIDER and the selected provider's settings."
        )
    elif isinstance(error, LLMRateLimitError):
        explanation = "LLM provider error: the rate limit was reached; try again later."
    elif isinstance(error, LLMResponseError):
        explanation = "LLM response error: no usable structured response was returned."
    elif isinstance(error, LLMProviderError):
        explanation = "LLM provider error: the request could not be completed."
    else:
        explanation = "LLM client error: the request could not be completed."
    return _safe_failure(explanation)


def _llm_error_category(error: LLMClientError) -> str:
    if isinstance(error, LLMConfigurationError):
        return "llm_configuration_error"
    if isinstance(error, LLMRateLimitError):
        return "llm_rate_limit_error"
    if isinstance(error, LLMResponseError):
        return "llm_response_error"
    if isinstance(error, LLMProviderError):
        if error.error_category != "unknown":
            return f"llm_{error.error_category}_error"
        return "llm_provider_error"
    return "llm_client_error"


def _record_provider_diagnostic(
    request: RequestObservation,
    error: LLMClientError,
) -> None:
    """Pass allowlisted provider diagnostics to optional telemetry only."""
    if isinstance(error, LLMProviderError):
        request.set_provider_diagnostic(
            error_category=error.error_category,
            http_status=error.http_status,
        )


def _cached_response_is_valid(response: SQLResponse, schema: DatabaseSchema) -> bool:
    """Recheck cached SQL before returning data from an external cache store."""
    try:
        statement = validate_sql_syntax(response.sql_query)
        if not _tables_metadata_match(statement, response.tables_used):
            return False
        validate_schema_references(statement, schema)
        validate_join_relationships(statement, schema)
        return True
    except SQLValidationError:
        return False


def _physical_table_names(statement: exp.Expression) -> set[str]:
    """Collect referenced physical tables, excluding CTE references and aliases."""
    cte_names = {
        cte.alias_or_name.casefold()
        for cte in statement.find_all(exp.CTE)
        if cte.alias_or_name
    }
    return {
        table.name.casefold()
        for table in statement.find_all(exp.Table)
        if table.name and table.name.casefold() not in cte_names
    }


def _tables_metadata_match(statement: exp.Expression, tables_used: list[str]) -> bool:
    actual_tables = _physical_table_names(statement)
    reported_tables = [table.casefold() for table in tables_used]
    return (
        len(reported_tables) == len(set(reported_tables))
        and set(reported_tables) == actual_tables
    )


def _validate_provider_output(candidate: object) -> SQLResponse:
    """Enforce the exact strict response contract at the application boundary."""
    if isinstance(candidate, SQLResponse):
        validated = SQLResponse.model_validate(candidate.model_dump(), strict=True)
        return candidate if validated == candidate else validated
    if isinstance(candidate, str):
        decoded = json.loads(candidate)
        return SQLResponse.model_validate(decoded, strict=True)
    return SQLResponse.model_validate(candidate, strict=True)


def _guardrail_failure(message: str) -> SQLResponse:
    return _safe_failure(message)


def _ui_cache_status(status: str) -> str:
    if status == "hit":
        return "HIT"
    if status == "disabled":
        return "DISABLED"
    if status == "unavailable":
        return "UNAVAILABLE"
    return "MISS"


def generate_sql(
    schema_text: str,
    question: str,
    provider: SQLProvider | None = None,
) -> SQLResponse:
    """Generate SQL and record a privacy-safe request lifecycle when configured.

    Langfuse is optional. Observability failures are isolated from the application;
    controlled backend failures remain safe responses and unexpected programming
    errors continue to propagate. SQL is never executed here.
    """
    telemetry = create_observability()
    pipeline_metadata = begin_pipeline_metadata()
    started_at = perf_counter()
    schema_provided = isinstance(schema_text, str) and bool(schema_text.strip())
    question_provided = isinstance(question, str) and bool(question.strip())

    with telemetry.observation(
        name="text_to_sql_request",
        metadata={"prompt_version": PROMPT_VERSION},
        input={
            "schema_provided": schema_provided,
            "question_provided": question_provided,
        },
    ) as root:
        request = RequestObservation(
            telemetry,
            root,
            telemetry.current_trace_id(root),
        )
        try:
            response = _generate_sql(
                schema_text,
                question,
                provider,
                request,
                pipeline_metadata,
            )
        except Exception:
            request.fail("unexpected_error")
            request.finish(status="error", started_at=started_at)
            raise

        if response.sql_query.strip():
            status = "success"
        else:
            status = "failure"
            if request.failure_category is None:
                request.fail("semantic_safe_failure")
        request.finish(status=status, started_at=started_at)
        return response


def _generate_sql(
    schema_text: str,
    question: str,
    provider: SQLProvider | None,
    request: RequestObservation,
    pipeline_metadata: PipelineMetadata,
) -> SQLResponse:
    """Run the established pipeline, adding sanitized stage observations."""
    with request.stage("input_validation") as stage:
        decision = validate_input_guardrails(schema_text, question)
        if not decision.allowed:
            code = decision.code or "input_guardrail_blocked"
            message = decision.message or "Input guardrail blocked this request."
            pipeline_metadata.block(code, message)
            request.set_guardrail_status("BLOCKED", code)
            request.fail(code)
            stage.fail("input_guardrail_blocked")
            stage.update(output={"status": "blocked", "reason_code": code})
            return _guardrail_failure(message)
        stage.update(output={"status": "passed"})
        request.set_guardrail_status("PASSED")

    with request.stage("schema_parsing") as stage:
        try:
            schema = parse_schema(schema_text)
        except SchemaParseError as error:
            stage.fail("schema_parse_error")
            request.fail("schema_parse_error")
            request.set_validation_outcome("schema_validation", "failed")
            message = f"Schema input error: {error}"
            pipeline_metadata.block("schema_invalid", message)
            request.set_guardrail_status("BLOCKED", "schema_invalid")
            return _guardrail_failure(message)
        stage.update(output={"status": "success", "table_count": len(schema.tables)})

    with request.stage("prompt_preparation") as stage:
        instructions, input_text = build_prompt(schema, question)
        stage.update(output={"status": "success", "prompt_version": PROMPT_VERSION})

    with request.stage("provider_selection") as stage:
        try:
            active_provider = provider if provider is not None else provider_from_env()
        except LLMClientError as error:
            category = _llm_error_category(error)
            stage.fail(category)
            request.fail(category)
            _record_provider_diagnostic(request, error)
            return _llm_failure(error)

        provider_name = getattr(active_provider, "provider_name", "custom")
        if not isinstance(provider_name, str) or not provider_name:
            provider_name = "custom"
        model = getattr(active_provider, "model", None)
        if not isinstance(model, str):
            model = None
        request.set_provider(provider_name, model)
        provider_metadata = {"provider": provider_name}
        if model:
            provider_metadata["model"] = model
        stage.update(
            output={"status": "success"},
            metadata=provider_metadata,
        )

    response_cache = cache_from_env()
    cache_key = build_cache_key(
        schema=schema,
        question=question,
        provider=provider_name,
        model=model,
        prompt_version=PROMPT_VERSION,
        application_version=APPLICATION_CACHE_VERSION,
    )
    with request.stage("response_cache_lookup") as stage:
        try:
            lookup = response_cache.get(cache_key)
        except Exception:
            # A cache implementation or Redis outage must not block generation.
            lookup = None

        if lookup is not None and lookup.status == "hit" and lookup.response is not None:
            if _cached_response_is_valid(lookup.response, schema):
                request.set_response_source("cache")
                request.set_validation_outcome("pydantic_validation", "passed")
                request.set_validation_outcome("sqlglot_validation", "passed")
                request.set_validation_outcome("schema_validation", "passed")
                pipeline_metadata.cache_status = "HIT"
                request.set_cache_status("HIT")
                pipeline_metadata.guardrail_status = "PASSED"
                request.set_guardrail_status("PASSED")
                with request.stage("output_guardrail") as output_stage:
                    output_stage.update(
                        output={"status": "passed", "source": "validated_cache"}
                    )
                stage.update(output={"status": "hit", "cache_hit": True})
                return lookup.response
            try:
                response_cache.delete(cache_key)
            except Exception:
                pass
            lookup_status = "invalid_entry"
        else:
            lookup_status = lookup.status if lookup is not None else "unavailable"

        cache_status = _ui_cache_status(lookup_status)
        pipeline_metadata.cache_status = cache_status  # type: ignore[assignment]
        request.set_cache_status(cache_status)
        stage.update(output={"status": lookup_status, "cache_hit": False})

    with request.generation(provider=provider_name, model=model) as generation:
        try:
            candidate = active_provider.parse_response(
                instructions=instructions,
                input_text=input_text,
            )
            request.set_response_source("live_provider")
        except LLMResponseError as error:
            category = _llm_error_category(error)
            generation.fail(category)
            request.fail("output_guardrail_blocked")
            request.set_validation_outcome("pydantic_validation", "failed")
            pipeline_metadata.block(
                "output_contract_invalid",
                "Output guardrail blocked a malformed, incomplete, or refused model response.",
            )
            request.set_guardrail_status("BLOCKED", "output_contract_invalid")
            with request.stage("output_guardrail") as output_stage:
                output_stage.fail("output_contract_invalid")
            return _llm_failure(error)
        except LLMClientError as error:
            category = _llm_error_category(error)
            generation.fail(category)
            request.fail(category)
            _record_provider_diagnostic(request, error)
            return _llm_failure(error)
        generation.update(output={"status": "structured_response_received"})

    with request.stage("output_guardrail") as stage:
        try:
            response = _validate_provider_output(candidate)
        except (ValidationError, ValueError, TypeError):
            request.set_validation_outcome("pydantic_validation", "failed")
            code = "output_contract_invalid"
            message = (
                "Output guardrail blocked the model response because it did not match "
                "the required four-field SQLResponse format."
            )
            stage.fail(code)
            request.fail("output_guardrail_blocked")
            request.set_guardrail_status("BLOCKED", code)
            pipeline_metadata.block(code, message)
            return _guardrail_failure(message)
        request.set_validation_outcome("pydantic_validation", "passed")
        stage.update(output={"status": "passed", "contract_fields": 4})
        request.set_guardrail_status("PASSED")

    if not response.sql_query.strip():
        if (
            response.sql_query != ""
            or response.tables_used
            or response.conditions_applied
        ):
            request.fail("safe_failure_metadata_cleared")
            message = "Output guardrail cleared unsupported metadata from a safe failure."
            request.set_guardrail_status("BLOCKED", "safe_failure_metadata_invalid")
            pipeline_metadata.block("safe_failure_metadata_invalid", message)
            return _safe_failure(response.explanation)
        request.set_validation_outcome("sqlglot_validation", "not_applicable")
        request.set_validation_outcome("schema_validation", "not_applicable")
        return response

    with request.stage("sql_syntax_validation") as stage:
        try:
            statement = validate_sql_syntax(response.sql_query)
        except SQLValidationError as error:
            request.set_validation_outcome("sqlglot_validation", "failed")
            stage.fail("sql_syntax_validation_error")
            request.fail("sql_syntax_validation_error")
            request.set_guardrail_status("BLOCKED", "sql_syntax_invalid")
            pipeline_metadata.block(
                "sql_syntax_invalid",
                "Output guardrail blocked SQL that failed syntax or read-only checks.",
            )
            return _safe_failure(str(error))
        request.set_validation_outcome("sqlglot_validation", "passed")
        stage.update(output={"status": "success"})

    with request.stage("response_metadata_validation") as stage:
        if not _tables_metadata_match(statement, response.tables_used):
            request.set_validation_outcome("schema_validation", "failed")
            code = "table_metadata_invalid"
            message = (
                "Output guardrail blocked the response because tables_used did not "
                "match the physical tables referenced by the SQL."
            )
            stage.fail(code)
            request.fail("output_guardrail_blocked")
            request.set_guardrail_status("BLOCKED", code)
            pipeline_metadata.block(code, message)
            return _guardrail_failure(message)
        stage.update(output={"status": "passed", "tables_match_sql": True})

    with request.stage("schema_reference_validation") as stage:
        try:
            validate_schema_references(statement, schema)
        except SQLValidationError as error:
            request.set_validation_outcome("schema_validation", "failed")
            stage.fail("schema_reference_validation_error")
            request.fail("schema_reference_validation_error")
            request.set_guardrail_status("BLOCKED", "schema_reference_invalid")
            pipeline_metadata.block(
                "schema_reference_invalid",
                "Output guardrail blocked SQL with an unsupported table or column reference.",
            )
            return _safe_failure(str(error))
        stage.update(output={"status": "success"})

    with request.stage("join_relationship_validation") as stage:
        try:
            validate_join_relationships(statement, schema)
        except SQLValidationError as error:
            request.set_validation_outcome("schema_validation", "failed")
            stage.fail("join_relationship_validation_error")
            request.fail("join_relationship_validation_error")
            request.set_guardrail_status("BLOCKED", "join_relationship_invalid")
            pipeline_metadata.block(
                "join_relationship_invalid",
                "Output guardrail blocked a JOIN without a declared schema relationship.",
            )
            return _safe_failure(str(error))
        request.set_validation_outcome("schema_validation", "passed")
        stage.update(output={"status": "success"})

    with request.stage("response_cache_store") as stage:
        try:
            store_status = response_cache.set(cache_key, response)
        except Exception:
            store_status = "unavailable"
        if store_status == "unavailable":
            pipeline_metadata.cache_status = "UNAVAILABLE"
            request.set_cache_status("UNAVAILABLE")
        elif store_status == "disabled":
            pipeline_metadata.cache_status = "DISABLED"
            request.set_cache_status("DISABLED")
        stage.update(output={"status": store_status})

    return response

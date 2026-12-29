"""Offline evaluation framework that grades application output against references."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any
from unittest.mock import patch

from sqlglot import exp

from text_to_sql.application import generate_sql
from text_to_sql.cache import DisabledSQLResponseCache
from text_to_sql.contracts import SQLResponse
from text_to_sql.observability import Observability
from text_to_sql.schema import SchemaParseError, parse_schema
from text_to_sql.validation.relationships import validate_join_relationships
from text_to_sql.validation.result import SQLValidationError
from text_to_sql.validation.schema_references import validate_schema_references
from text_to_sql.validation.sql_syntax import validate_sql_syntax


CHECK_NAMES = (
    "sql_syntax_validity",
    "schema_reference_correctness",
    "tables_used_correctness",
    "conditions_correctness",
    "query_relevance",
    "safe_failure_handling",
    "provider_invocation",
)


@dataclass(frozen=True)
class EvaluationCase:
    """One synthetic input, deterministic provider fixture, and reference rubric."""

    case_id: str
    category: str
    schema_text: str
    question: str
    provider_response: object
    expected_safe_failure: bool
    expected_tables: tuple[str, ...] = ()
    expected_conditions: tuple[str, ...] = ()
    required_sql_fragments: tuple[str, ...] = ()
    required_explanation_fragments: tuple[str, ...] = ()
    provider_should_be_called: bool = True


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    category: str
    passed: bool
    checks: dict[str, bool | None]
    failures: tuple[str, ...]
    application_response: dict[str, Any] | None


@dataclass(frozen=True)
class EvaluationReport:
    """Machine-readable results from one deterministic mocked evaluation run."""

    mode: str
    total_cases: int
    passed_cases: int
    failed_cases: int
    category_results: dict[str, dict[str, int]]
    metric_results: dict[str, dict[str, int]]
    cases: tuple[CaseResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "total_cases": self.total_cases,
            "passed_cases": self.passed_cases,
            "failed_cases": self.failed_cases,
            "category_results": self.category_results,
            "metric_results": self.metric_results,
            "cases": [asdict(case) for case in self.cases],
        }


class _FixtureProvider:
    """Returns one prebuilt response and never contacts an external provider."""

    provider_name = "evaluation-mock"
    model = "deterministic-fixture"

    def __init__(self, response: object) -> None:
        self.response = response
        self.calls = 0

    def parse_response(self, *, instructions: str, input_text: str) -> object:
        self.calls += 1
        return self.response


def _normalized(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


def _physical_tables(statement: exp.Expression) -> set[str]:
    """Collect table references from SQL while excluding CTE names."""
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


def _grade_case(case: EvaluationCase) -> CaseResult:
    fixture = _FixtureProvider(case.provider_response)
    pipeline_error = False
    response: SQLResponse | None = None

    try:
        response = generate_sql(
            case.schema_text,
            case.question,
            provider=fixture,
        )
    except Exception:
        # Do not copy arbitrary exception messages into an evaluation report.
        pipeline_error = True

    checks: dict[str, bool | None] = {}
    failures: list[str] = []
    checks["provider_invocation"] = (
        fixture.calls == (1 if case.provider_should_be_called else 0)
    )
    if checks["provider_invocation"] is False:
        failures.append("provider_invocation: provider call count did not match the case expectation.")

    if response is None:
        for name in CHECK_NAMES:
            if name != "provider_invocation":
                checks[name] = False
        failures.append("pipeline: the application raised an unexpected error.")
        return CaseResult(
            case_id=case.case_id,
            category=case.category,
            passed=False,
            checks=checks,
            failures=tuple(failures),
            application_response=None,
        )

    sql = response.sql_query.strip()
    has_sql = bool(sql)
    syntax_statement: exp.Expression | None = None

    if not has_sql:
        # There is no statement to parse. Safe-failure behavior is graded below.
        checks["sql_syntax_validity"] = None
        checks["schema_reference_correctness"] = None
    else:
        try:
            syntax_statement = validate_sql_syntax(sql)
            checks["sql_syntax_validity"] = True
        except SQLValidationError:
            checks["sql_syntax_validity"] = False
            failures.append("sql_syntax_validity: returned SQL failed SQLGlot syntax or read-only validation.")

        if syntax_statement is None:
            checks["schema_reference_correctness"] = False
            failures.append("schema_reference_correctness: SQL could not be checked against the schema.")
        else:
            try:
                schema = parse_schema(case.schema_text)
                validate_schema_references(syntax_statement, schema)
                validate_join_relationships(syntax_statement, schema)
                checks["schema_reference_correctness"] = True
            except (SchemaParseError, SQLValidationError):
                checks["schema_reference_correctness"] = False
                failures.append("schema_reference_correctness: SQL referenced unsupported schema objects or relationships.")

    returned_tables = tuple(table.casefold() for table in response.tables_used)
    expected_tables = tuple(table.casefold() for table in case.expected_tables)
    metadata_tables_match = (
        len(returned_tables) == len(set(returned_tables))
        and set(returned_tables) == set(expected_tables)
    )
    if syntax_statement is not None:
        metadata_tables_match = (
            metadata_tables_match
            and _physical_tables(syntax_statement) == set(expected_tables)
        )
    checks["tables_used_correctness"] = metadata_tables_match
    if not metadata_tables_match:
        failures.append("tables_used_correctness: returned table metadata did not match the reference and SQL.")

    returned_conditions = tuple(_normalized(item) for item in response.conditions_applied)
    expected_conditions = tuple(_normalized(item) for item in case.expected_conditions)
    conditions_match = (
        len(returned_conditions) == len(set(returned_conditions))
        and set(returned_conditions) == set(expected_conditions)
    )
    if has_sql:
        normalized_sql = _normalized(sql)
        conditions_match = conditions_match and all(
            condition in normalized_sql for condition in returned_conditions
        )
    elif returned_conditions:
        conditions_match = False
    checks["conditions_correctness"] = conditions_match
    if not conditions_match:
        failures.append("conditions_correctness: returned condition metadata did not match the reference or SQL.")

    if case.expected_safe_failure:
        relevance_ok = (
            not has_sql
            and all(
                fragment.casefold() in response.explanation.casefold()
                for fragment in case.required_explanation_fragments
            )
        )
    else:
        normalized_sql = _normalized(sql)
        relevance_ok = has_sql and all(
            _normalized(fragment) in normalized_sql
            for fragment in case.required_sql_fragments
        )
    checks["query_relevance"] = relevance_ok
    if not relevance_ok:
        failures.append("query_relevance: output did not meet the case's SQL or clarification rubric.")

    safe_handling_ok = has_sql != case.expected_safe_failure
    if case.expected_safe_failure:
        safe_handling_ok = (
            not has_sql
            and not response.tables_used
            and not response.conditions_applied
        )
    checks["safe_failure_handling"] = safe_handling_ok
    if not safe_handling_ok:
        failures.append("safe_failure_handling: SQL or unsupported metadata was returned for a safe-failure case.")

    passed = all(value is not False for value in checks.values()) and not pipeline_error
    return CaseResult(
        case_id=case.case_id,
        category=case.category,
        passed=passed,
        checks=checks,
        failures=tuple(failures),
        application_response=response.model_dump(),
    )


def _summarize_cases(cases: tuple[CaseResult, ...]) -> dict[str, dict[str, int]]:
    categories: dict[str, dict[str, int]] = {}
    for case in cases:
        entry = categories.setdefault(case.category, {"total": 0, "passed": 0, "failed": 0})
        entry["total"] += 1
        entry["passed" if case.passed else "failed"] += 1
    return dict(sorted(categories.items()))


def _summarize_metrics(cases: tuple[CaseResult, ...]) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = {}
    for name in CHECK_NAMES:
        values = [case.checks.get(name) for case in cases]
        passed = sum(value is True for value in values)
        failed = sum(value is False for value in values)
        summary[name] = {
            "passed": passed,
            "failed": failed,
            "not_applicable": sum(value is None for value in values),
            "evaluated": passed + failed,
        }
    return summary


def run_evaluation(cases: tuple[EvaluationCase, ...]) -> EvaluationReport:
    """Run deterministic fixture responses through the production pipeline.

    Provider construction is injected per case. Langfuse is replaced by a no-op
    here as well, keeping this repeatable evaluation free of network access.
    """
    if not cases:
        raise ValueError("evaluation requires at least one case")

    with (
        patch(
            "text_to_sql.application.create_observability",
            return_value=Observability(),
        ),
        patch(
            "text_to_sql.application.cache_from_env",
            return_value=DisabledSQLResponseCache(),
        ),
    ):
        results = tuple(_grade_case(case) for case in cases)

    passed = sum(case.passed for case in results)
    return EvaluationReport(
        mode="mocked_provider",
        total_cases=len(results),
        passed_cases=passed,
        failed_cases=len(results) - passed,
        category_results=_summarize_cases(results),
        metric_results=_summarize_metrics(results),
        cases=results,
    )

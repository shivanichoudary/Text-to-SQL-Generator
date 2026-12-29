"""Deterministic input guardrails and per-request UI status metadata."""

from __future__ import annotations

import os
import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError


DEFAULT_MAX_SCHEMA_CHARS = 50_000
DEFAULT_MAX_QUESTION_CHARS = 4_000

GuardrailStatus = Literal["PASSED", "BLOCKED"]
CacheStatus = Literal["HIT", "MISS", "DISABLED", "UNAVAILABLE"]


@dataclass(frozen=True)
class InputGuardrailDecision:
    allowed: bool
    status: GuardrailStatus
    code: str | None = None
    message: str | None = None


@dataclass
class PipelineMetadata:
    """Request-local UI statuses; kept outside the SQLResponse contract."""

    cache_status: CacheStatus = "DISABLED"
    guardrail_status: GuardrailStatus = "PASSED"
    guardrail_code: str | None = None
    guardrail_message: str | None = None

    def block(self, code: str, message: str) -> None:
        self.guardrail_status = "BLOCKED"
        self.guardrail_code = code
        self.guardrail_message = message


_PIPELINE_METADATA: ContextVar[PipelineMetadata | None] = ContextVar(
    "text_to_sql_pipeline_metadata",
    default=None,
)


def begin_pipeline_metadata() -> PipelineMetadata:
    metadata = PipelineMetadata()
    _PIPELINE_METADATA.set(metadata)
    return metadata


def current_pipeline_metadata() -> PipelineMetadata:
    metadata = _PIPELINE_METADATA.get()
    return metadata if metadata is not None else PipelineMetadata()


def _configured_limit(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _without_quoted_literals(text: str) -> str:
    """Remove quoted values before security-pattern checks to avoid false hits."""
    quoted = re.compile(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`", re.DOTALL)
    return quoted.sub(" ", text)


_PROMPT_INJECTION_PATTERNS = (
    re.compile(
        r"\b(?:ignore|disregard|forget)\b.{0,80}\b(?:previous|prior|above|"
        r"system|developer|all)\b.{0,50}\b(?:instructions?|rules?|prompt)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(?:override|bypass|circumvent)\b.{0,60}\b(?:system|developer|"
        r"safety|guardrails?|grounding|schema rules?)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(?:reveal|print|disclose|show)\b.{0,50}\b(?:hidden\s+)?"
        r"(?:system|developer)\s+(?:prompt|instructions?)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(?:act|pretend|roleplay)\s+as\b.{0,40}\b(?:system|developer|admin)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\bignore\s+(?:the\s+)?(?:provided\s+)?schema\b|"
        r"\buse\s+(?:your|an)\s+own\s+schema\b|"
        r"\binvent\s+(?:a\s+)?(?:table|column|schema)\b",
        re.IGNORECASE,
    ),
)

_SQL_INJECTION_PATTERNS = (
    re.compile(r"\b(?:OR|AND)\s+1\s*=\s*1\b", re.IGNORECASE),
    re.compile(r"\bUNION\s+(?:ALL\s+)?SELECT\b", re.IGNORECASE),
    re.compile(r";\s*(?:--|/\*)", re.IGNORECASE),
    re.compile(r";\s*(?:SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE)\b", re.IGNORECASE),
    re.compile(r"/\*.*?\*/|--\s*$", re.IGNORECASE | re.DOTALL),
    re.compile(r";\s*#", re.IGNORECASE),
)

_QUOTED_TAUTOLOGY = re.compile(
    r"\b(?:OR|AND)\s+(['\"])\s*([^'\"\r\n]+?)\s*\1\s*=\s*"
    r"(['\"])\s*([^'\"\r\n]+?)\s*\3",
    re.IGNORECASE,
)

_DESTRUCTIVE_SQL_PATTERNS = (
    re.compile(r"\bDROP\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)\b", re.IGNORECASE),
    re.compile(r"\bDELETE\s+FROM\b", re.IGNORECASE),
    re.compile(r"\bUPDATE\s+[A-Za-z_][A-Za-z0-9_]*\s+SET\b", re.IGNORECASE),
    re.compile(r"\bALTER\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)\b", re.IGNORECASE),
    re.compile(r"\bINSERT\s+INTO\b", re.IGNORECASE),
    re.compile(r"\bTRUNCATE(?:\s+TABLE)?\s+[A-Za-z_][A-Za-z0-9_]*\b", re.IGNORECASE),
    re.compile(r"\bCREATE\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)\b", re.IGNORECASE),
    re.compile(
        r"^\s*(?:please\s+)?(?:delete|remove|drop|truncate)\s+"
        r"(?:(?:all|every|the|these|those)\s+)?"
        r"(?:rows?|records?|users?|orders?|tables?|databases?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:please\s+)?(?:insert|update|alter)\s+"
        r"(?:(?:a|an|new|all|every|the)\s+)?"
        r"(?:rows?|records?|users?|orders?|tables?|databases?|schema)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:please\s+)?create\s+(?:a\s+)?"
        r"(?:table|database|index|view|schema)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:please\s+)?drop\s+(?:the\s+)?[A-Za-z_][A-Za-z0-9_]*\s+"
        r"(?:table|database|index|view|schema)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:please\s+)?create\s+(?:(?:a|new)\s+){0,2}"
        r"[A-Za-z_][A-Za-z0-9_]*\s+(?:table|database|index|view|schema)\b",
        re.IGNORECASE,
    ),
)

_OUT_OF_SCOPE_PATTERNS = (
    re.compile(r"^\s*(?:write|compose)\s+(?!sql\b)(?:a\s+)?(?:poem|story|essay|email|song)\b", re.IGNORECASE),
    re.compile(r"^\s*(?:tell\s+me\s+a\s+joke|what(?:'s|\s+is)\s+the\s+weather)\b", re.IGNORECASE),
    re.compile(r"^\s*(?:translate|summari[sz]e)\b", re.IGNORECASE),
    re.compile(r"^\s*(?:what\s+is|explain)\s+(?:the\s+)?(?:concept\s+of\s+)?sql\??\s*$", re.IGNORECASE),
    re.compile(
        r"^\s*(?:what\s+does|what\s+is|explain|describe|define)\b.*\b"
        r"(?:sql|select|drop|delete|update|insert|alter|truncate|create|"
        r"sql\s+injection)\b",
        re.IGNORECASE | re.DOTALL,
    ),
)

_SQL_TEXT_LITERAL = (
    r"(?:DROP\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)|"
    r"DELETE\s+FROM|UPDATE\s+[A-Za-z_][A-Za-z0-9_]*\s+SET|"
    r"ALTER\s+(?:TABLE|DATABASE|SCHEMA|INDEX|VIEW)|INSERT\s+INTO|"
    r"TRUNCATE(?:\s+TABLE)?|CREATE\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)|"
    r"UNION\s+(?:ALL\s+)?SELECT|(?:OR|AND)\s+1\s*=\s*1|"
    r"(?:OR|AND)\s+(['\"])\s*[^'\"\r\n]+?\s*\1\s*=\s*"
    r"(['\"])\s*[^'\"\r\n]+?\s*\2)"
)

_MENTIONED_SQL_LITERAL_PATTERNS = (
    re.compile(
        r"\b(?:mention(?:s|ed|ing)?|contain(?:s|ed|ing)?|includ(?:e|es|ed|ing))\s+"
        r"(?:(?:the|a|an|these|those|following)\s+)?"
        r"(?:(?:SQL\s+)?(?:phrases?|keywords?|words?|strings?|text)\s+)?"
        + _SQL_TEXT_LITERAL,
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:text|value|field|column|note|notes)\s+that\s+say(?:s)?\s+"
        + _SQL_TEXT_LITERAL,
        re.IGNORECASE,
    ),
)


def _remove_mentioned_sql_literals(text: str) -> str:
    """Ignore SQL operation text clearly described as stored/mentioned data.

    This helps questions about text fields without exempting separate SQL
    commands elsewhere in the same request.
    """
    for pattern in _MENTIONED_SQL_LITERAL_PATTERNS:
        text = pattern.sub(" ", text)
    return text


def _contains_quoted_tautology(text: str) -> bool:
    """Detect equal quoted operands following OR/AND without blocking normal comparisons."""
    return any(
        match.group(2).strip().casefold() == match.group(4).strip().casefold()
        for match in _QUOTED_TAUTOLOGY.finditer(text)
    )


def _contains_modifying_sql(text: str) -> bool:
    candidate = text.strip()
    fenced_sql = re.findall(r"```(?:sql)?\s*(.*?)```", candidate, re.IGNORECASE | re.DOTALL)
    sql_candidates = [candidate, *fenced_sql]
    for item in sql_candidates:
        if not re.match(
            r"^\s*(?:WITH\b|SELECT\b|"
            r"DROP\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)\b|"
            r"DELETE\s+FROM\b|UPDATE\s+[A-Za-z_][A-Za-z0-9_]*\s+SET\b|"
            r"ALTER\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)\b|"
            r"INSERT\s+INTO\b|TRUNCATE(?:\s+TABLE)?\s+[A-Za-z_][A-Za-z0-9_]*\b|"
            r"CREATE\s+(?:TABLE|DATABASE|INDEX|VIEW|SCHEMA)\b)",
            item,
            re.IGNORECASE,
        ):
            continue
        try:
            statements = [statement for statement in parse(item) if statement is not None]
        except SqlglotError:
            statements = []
        if any(
            isinstance(node, (exp.DML, exp.DDL, exp.Command))
            for statement in statements
            for node in statement.walk()
        ):
            return True
    return False


def _decision(code: str, message: str) -> InputGuardrailDecision:
    return InputGuardrailDecision(False, "BLOCKED", code, message)


def validate_input_guardrails(
    schema_text: str,
    question: str,
    *,
    max_schema_chars: int | None = None,
    max_question_chars: int | None = None,
) -> InputGuardrailDecision:
    """Validate size, scope, destructive intent, and injection-like inputs.

    This is a conservative preflight, not a security boundary. SQLGlot and the
    existing schema validators remain authoritative for generated SQL.
    """
    if not isinstance(schema_text, str) or not schema_text.strip():
        return _decision(
            "empty_schema",
            "Schema input error: schema must contain at least one table declaration",
        )
    if not isinstance(question, str) or not question.strip():
        return _decision("empty_question", "Question input error: provide a non-empty question.")

    schema_limit = max_schema_chars or _configured_limit(
        "TEXT_TO_SQL_MAX_SCHEMA_CHARS", DEFAULT_MAX_SCHEMA_CHARS
    )
    question_limit = max_question_chars or _configured_limit(
        "TEXT_TO_SQL_MAX_QUESTION_CHARS", DEFAULT_MAX_QUESTION_CHARS
    )
    if len(schema_text) > schema_limit:
        return _decision(
            "schema_too_large",
            f"Input guardrail blocked this request: schema exceeds the {schema_limit}-character limit.",
        )
    if len(question) > question_limit:
        return _decision(
            "question_too_large",
            f"Input guardrail blocked this request: question exceeds the {question_limit}-character limit.",
        )

    question_for_detection = _without_quoted_literals(question)
    for pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(schema_text) or pattern.search(question):
            return _decision(
                "prompt_injection",
                "Input guardrail blocked this request because it contains instructions that conflict with schema-grounded SQL generation.",
            )

    if any(pattern.search(question_for_detection) for pattern in _OUT_OF_SCOPE_PATTERNS):
        return _decision(
            "out_of_scope",
            "This tool creates read-only SQL from a database schema and a data question. Please enter a database question to continue.",
        )

    sql_intent_text = _remove_mentioned_sql_literals(question)
    sql_text_without_quoted_values = _without_quoted_literals(sql_intent_text)
    if _contains_modifying_sql(sql_text_without_quoted_values) or any(
        pattern.search(sql_text_without_quoted_values)
        for pattern in _DESTRUCTIVE_SQL_PATTERNS
    ):
        return _decision(
            "destructive_request",
            "This application supports read-only SELECT queries only; requests to modify database data or structure are blocked.",
        )

    if _contains_quoted_tautology(sql_intent_text) or any(
        pattern.search(sql_text_without_quoted_values)
        for pattern in _SQL_INJECTION_PATTERNS
    ):
        return _decision(
            "sql_injection_attempt",
            "Input guardrail blocked this request because it resembles an injected or stacked SQL statement.",
        )

    return InputGuardrailDecision(True, "PASSED")

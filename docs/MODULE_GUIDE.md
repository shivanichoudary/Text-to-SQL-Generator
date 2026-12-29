# Module Guide

This guide explains the main project modules in presentation-friendly language.
The short interview descriptions emphasize each module’s responsibility and how
data moves through the application.

## Request and response modules

| Module | What it does and why it exists | Input → output | Called by |
|---|---|---|---|
| `app.py` | Provides the Gradio form and result display. It keeps UI code separate from prompt, provider, and validation logic. | Schema text and question → rendered `SQLResponse` or generic UI error | Gradio runs the file; it calls `generate_sql()` on submit |
| `text_to_sql/application.py` | Orchestrates the end-to-end request and is the only pipeline entry point. It handles controlled failures and orders the validators. | Schema text, question, optional injected provider → `SQLResponse` | `app.py`, tests, and the Stage 11 evaluator |
| `text_to_sql/contracts.py` | Defines the exact result type so provider output and app results have a stable shape. Strict validation rejects wrong types and extra fields. | Parsed Python object → validated `SQLResponse` | OpenAI and Groq adapters; application and UI use the type |
| `text_to_sql/guardrails.py` | Checks required input, configurable size limits, out-of-scope/destructive input, and common injection patterns. It also holds request-local cache and guardrail UI status outside `SQLResponse`. | Schema/question → allow/block decision and separate UI metadata | `generate_sql()` and the Gradio handler |

**Interview explanation:** “The UI only collects inputs and renders results. The
application module coordinates parsing, prompting, provider selection, and
validation. `SQLResponse` keeps every result to the required four fields.”

## Schema and prompt modules

| Module | What it does and why it exists | Input → output | Called by |
|---|---|---|---|
| `text_to_sql/schema.py` | Parses user-provided compact schema text or generic `CREATE TABLE` DDL. Frozen dataclasses represent tables, columns, types, and explicitly declared foreign keys. | Schema string → immutable `DatabaseSchema`; invalid input raises `SchemaParseError` | `generate_sql()` |
| `text_to_sql/prompting/template.py` | Holds versioned model instructions and a pure prompt builder. It keeps system rules separate from schema/question data and serializes that data as JSON. | `DatabaseSchema` and question → system instructions plus JSON input text | `generate_sql()` passes both strings to a provider |

**Interview explanation:** “I parse schema first so the model receives a controlled
representation of only the user’s declared tables, columns, and foreign keys. The
prompt builder is pure; it doesn’t call the model.”

## Provider modules

| Module | What it does and why it exists | Input → output | Called by |
|---|---|---|---|
| `text_to_sql/llm/provider_factory.py` | Implements the shared `SQLProvider` protocol and selects a provider from `LLM_PROVIDER`. It defaults to OpenAI when unset. | Environment configuration → OpenAI or Groq provider | `generate_sql()` and the connectivity/evaluation scripts |
| `text_to_sql/llm/client.py` | Implements the OpenAI adapter using the Responses API parser and checks its parsed structured result. It also defines controlled LLM error types. | Prompt instructions and input text → validated `SQLResponse` or controlled LLM error | Provider factory; used through the shared provider interface |
| `text_to_sql/llm/groq.py` | Implements Groq via the OpenAI-compatible endpoint. It requests strict JSON Schema output for listed model IDs and JSON-object mode otherwise, then validates locally with Pydantic. | Prompt instructions and input text → validated `SQLResponse` or controlled LLM error | Provider factory; used through the shared provider interface |

Both adapters read their own provider’s key and model from process environment or
`.env`. Their error messages do not include raw provider details. No API key is
printed by these modules.

**Interview explanation:** “The factory lets the app use one provider interface
while keeping provider-specific request and response handling in separate
adapters. Regardless of provider, the result has to satisfy the same Pydantic
contract before application validation.”

## SQL validation modules

| Module | What it checks | Input → output | Called by |
|---|---|---|---|
| `text_to_sql/validation/sql_syntax.py` | SQLGlot parsing, one non-empty statement, read-only `SELECT`, and restricted constructs such as write operations, row locks, `SELECT INTO`, and unsafe JOIN forms. | SQL text → SQLGlot AST or `SQLValidationError` | `generate_sql()` |
| `text_to_sql/validation/schema_references.py` | Whether physical tables and referenced columns exist in the supplied schema. It resolves aliases, CTEs, subqueries, qualified/unqualified columns, and correlated references where supported. | SQLGlot AST and `DatabaseSchema` → pass or `SQLValidationError` | `generate_sql()` after syntax validation |
| `text_to_sql/validation/relationships.py` | Whether each non-cross JOIN matches an explicitly declared foreign key. Similar names do not prove a relationship. | SQLGlot AST and foreign-key metadata → pass or `SQLValidationError` | `generate_sql()` after schema-reference validation |
| `text_to_sql/validation/result.py` | Defines the controlled error type shared by validators. | Error message → `SQLValidationError` instance | Validation modules |

**Interview explanation:** “The model proposes SQL, but SQLGlot and the supplied
schema provide deterministic checks before the application returns it. These
checks do not run SQL or prove the query is business-correct.”

## Scripts and tests

| Module or folder | What it does | Inputs / outputs | How it is used |
|---|---|---|---|
| `scripts/_bootstrap.py` | Adds the project root to `sys.path` so scripts can import `text_to_sql` when run directly. | Script location → Python import path | Imported by both scripts |
| `scripts/check_llm_connection.py` | Sends one small request to the selected provider to check configured connectivity. | Local provider configuration → success/failure message | Run manually; it is not part of app startup or offline tests |
| `scripts/evaluate_stage11_live.py` | Optionally runs exactly three fixed real-provider evaluation cases with retries disabled and grades model output separately from application output. | Explicit `--enable-real-llm` flag and provider config → printed inputs, model/app responses, and statuses | Run manually only when those real API requests are intended |
| `tests/` | Uses `unittest`, mocked providers, and real local parsers/validators to cover the pipeline, UI, providers, and evaluation behavior offline. | Test fixtures → pass/fail results | Run with `python -m unittest discover -s tests -v` |

## Complete call sequence

1. `app.py` collects schema text and a question, then calls
   `application.generate_sql()`.
2. The application rejects blank, oversized, out-of-scope, destructive, or
   injection-like inputs before parsing or contacting the provider.
3. It calls `schema.parse_schema()` and the prompt builder.
4. `provider_factory.provider_from_env()` selects OpenAI or Groq unless a test
   provider was injected.
5. The provider adapter parses its model response; the application checks the
   exact four-field Pydantic contract.
6. Non-empty SQL goes through SQLGlot syntax and read-only checks, schema-reference
   validation, and explicit JOIN relationship validation.
7. A response is cached only after those checks pass. Cache and guardrail status
   are displayed separately from the response contract.
8. Empty-SQL semantic safe failures return with empty metadata. The UI displays
   the four-field response and separate statuses. No database is contacted.

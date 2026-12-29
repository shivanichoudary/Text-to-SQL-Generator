# Architecture

## Overview

The project is a small Python application with a Gradio front end and one
application entry point: `text_to_sql.application.generate_sql()`. The UI gathers
the schema text and question, then delegates all parsing, provider interaction, and
SQL checks to that pipeline. The app returns SQL as text only; it has no database
connection and never executes the result.

## Request-to-response flow

```mermaid
flowchart TD
    U[User enters schema and question] --> UI[Gradio app.py]
    UI --> APP[generate_sql in application.py]
    APP --> GUARD[Input guardrails]
    GUARD -->|blocked| SAFE[Safe SQLResponse: empty SQL and metadata]
    GUARD -->|passed| PARSE[parse_schema]
    PARSE -->|schema error| SAFE
    PARSE --> SCHEMA[Immutable DatabaseSchema]
    SCHEMA --> PROMPT[build_prompt]
    U -. question data .-> PROMPT
    PROMPT --> DATA[System instructions + JSON user-data payload]
    DATA --> SELECT{provider_from_env or injected provider}
    SELECT -->|LLM_PROVIDER=openai| OPENAI[OpenAI Responses API]
    SELECT -->|LLM_PROVIDER=groq| GROQ[Groq Chat Completions API]
    OPENAI --> CONTRACT[SQLResponse contract validation]
    GROQ --> CONTRACT
    CONTRACT --> OUT[Strict output contract guardrail]
    OUT --> EMPTY{SQL empty?}
    EMPTY -- yes, semantic safe failure --> SAFE
    EMPTY -- no --> SYNTAX[Read-only syntax and statement validation]
    SYNTAX --> META[Match tables_used to physical SQL tables]
    META --> REFS[Table and column schema-reference validation]
    REFS --> FK[Explicit foreign-key JOIN validation]
    FK --> RESULT[Return validated SQLResponse unchanged]
    SYNTAX -. controlled validation failure .-> SAFE
    REFS -. controlled validation failure .-> SAFE
    FK -. controlled validation failure .-> SAFE
    SAFE --> UI
    RESULT --> UI
    UI --> VIEW[Display result or safe-failure explanation]
```

The exact order is important. `generate_sql()` checks that the question is not
blank and applies size, scope, destructive-operation, and injection-pattern
checks before parsing the schema, building the prompt, or contacting the
provider. The schema and question are treated as user data. It then parses the schema, builds the prompt, chooses or accepts an injected
provider, and obtains a `SQLResponse`. An empty-SQL semantic safe failure skips SQL
validation and keeps its explanation while ensuring metadata is empty. Non-empty
SQL first passes strict Pydantic response validation, then goes through syntax/read-only validation, schema-reference validation, and
relationship validation in that order. Successful responses are returned
unchanged. Controlled schema, provider, and validation errors become the same
four-field response shape with empty SQL and metadata. Unexpected programming
errors propagate from the application layer; `app.py` catches them at the UI
boundary and shows a generic message.

Request-local cache and guardrail statuses are held outside `SQLResponse` and
shown separately in Gradio. Langfuse receives these coarse statuses and safe
error categories only; request content and generated output are not sent.
The application verifies `tables_used` against physical tables in the SQL AST.
It does not claim exact semantic equivalence for `conditions_applied`, whose
current string-list form cannot reliably represent all nested predicate trees.

## Main components

### UI and application orchestration

- `app.py` renders schema and question text areas, a submit button, a spinner, the
  four response sections, and separate cache/guardrail status indicators. It calls `generate_sql()` and contains no provider
  or SQL-generation logic of its own.
- `text_to_sql/application.py` is the sole request pipeline entry point. It
  handles input and controlled errors, calls the parser and prompt builder,
  selects the configured provider, and runs all SQL validators.
- `text_to_sql/contracts.py` defines `SQLResponse`: strict types, exactly four
  required fields, no extras, and a non-empty explanation.

### Schema and prompt

- `text_to_sql/schema.py` parses either the compact `Table name(columns)` format
  or generic-dialect `CREATE TABLE` statements. It extracts table names, columns,
  optional types, and explicitly declared foreign keys into frozen dataclasses.
  It rejects duplicates, malformed declarations, unresolved foreign-key targets,
  mixed schema formats, and unsupported DDL constructs.
- `text_to_sql/prompting/template.py` contains prompt version `stage11-v1`. Its
  pure `build_prompt()` function returns system instructions separately from a
  JSON payload containing parsed schema, explicit foreign keys, and the question.
  It tells the model not to invent schema facts, filter values, or JOIN
  relationships and to use empty SQL and metadata for semantic safe failures.

### Provider selection and LLM adapters

- `text_to_sql/llm/provider_factory.py` reads `LLM_PROVIDER`; `openai` is the
  default when it is unset. It returns an OpenAI or Groq provider implementing the
  shared `SQLProvider` protocol.
- `text_to_sql/llm/client.py` implements `OpenAIProvider` with the Responses API
  structured parser (`responses.parse(..., text_format=SQLResponse)`) and checks
  `output_parsed`.
- `text_to_sql/llm/groq.py` uses the OpenAI SDK at Groq’s compatible endpoint.
  For IDs in `GROQ_STRICT_JSON_SCHEMA_MODELS`, it requests strict JSON Schema
  output; for other configured IDs it requests JSON-object output. Both paths
  parse the JSON and validate it locally as `SQLResponse`.
- Both adapters turn timeout, connection, rate-limit, API, and invalid-response
  failures into controlled client errors without exposing raw provider details.
  Credentials are read from process environment variables or `.env`; no key is
  printed by the application.

### SQL validation

Validation is split into separate responsibilities:

1. `text_to_sql/validation/sql_syntax.py` parses the complete SQL with SQLGlot’s
   generic/default dialect. It requires exactly one non-empty read-only `SELECT`
   (including read-only CTEs, subqueries, and set operations). It rejects write
   statements and commands, `SELECT INTO`, row locks, `NATURAL JOIN`, and joins
   without explicit `ON` or `USING`. An explicit `CROSS JOIN` is allowed.
2. `text_to_sql/validation/schema_references.py` checks physical tables against
   the parsed schema and uses SQLGlot scopes/qualification to resolve aliases,
   CTEs, subqueries, correlated references, and qualified or unqualified columns.
   Unresolved and ambiguous references fail closed.
3. `text_to_sql/validation/relationships.py` checks non-cross JOINs against the
   foreign keys extracted from supplied DDL. Matching column names alone do not
   establish a relationship. The implementation supports direct physical-table
   JOINs, aliases, reversed equality direction, composite foreign keys, and
   compatible `USING` clauses. It rejects joins whose relationship cannot be
   proved, including joins through CTEs or derived sources.
4. `text_to_sql/validation/result.py` defines the controlled `SQLValidationError`
   shared by these validators.

SQLGlot parsing and reference checks do not establish business correctness or
guarantee compatibility with a specific database. No parsed SQL is executed.

## Errors and safe failures

The response contract has no status field, so a controlled failure uses an empty
`sql_query`, a non-empty `explanation`, and empty `tables_used` and
`conditions_applied` arrays. The model can return this shape when it recognizes
missing or ambiguous information. If a model instead returns non-empty SQL that
fails deterministic validation, the application discards that SQL and returns a
validation explanation with empty metadata. Provider and schema errors remain
separate from semantic safe failures.

The UI catches unexpected exceptions only to protect the user-facing page from
stack traces, provider details, and internal paths. The pipeline does not silently
convert unexpected bugs into ordinary safe failures.

## Test and evaluation boundaries

`tests/` uses `unittest` and mocked providers. Those tests verify deterministic
application behavior without API requests or database execution; they do not
prove how a real model will interpret an ambiguous question. The opt-in
`scripts/evaluate_stage11_live.py` has exactly three fixed cases and disables SDK
retries. It prints parsed model output separately from the application result and
grades each as `PASS`, `FAIL`, or `BLOCKED`. Do not run it unless the three real
provider requests are intended.

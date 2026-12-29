# Text-to-SQL Generator

A schema-grounded assistant that turns a business question into a read-only SQL draft and a short explanation. It accepts a schema supplied with each request, asks a configured language model for a structured answer, and checks the returned SQL before showing it. It does not connect to a database or execute SQL.

This project was built for Innomatics Research Labs Project 1, the Text-to-SQL assignment. Business users can describe the report they need, but may not know SQL and often rely on technical teams for routine queries. This application turns a user-supplied schema and plain-English question into a validated SQL draft with an explanation, without connecting to or executing against a database.

## Objectives

- Let users provide the schema instead of assuming a database structure.
- Translate a clear business question into read-only SQL and explain the result.
- Identify the tables and conditions represented by the generated SQL.
- Ask for clarification or return a safe failure when schema details or intent are missing.
- Validate generated SQL before displaying it, while keeping database execution out of scope.

## Main features

- Accepts the schema and natural-language question from the user.
- Supports a compact table format and a subset of generic `CREATE TABLE` DDL.
- Uses either OpenAI or Groq, selected by `LLM_PROVIDER`.
- Returns exactly four fields: `sql_query`, `explanation`, `tables_used`, and `conditions_applied`.
- Requests clarification for missing or materially ambiguous information instead of intentionally guessing.
- Validates read-only SQL syntax, schema references, and declared JOIN relationships.
- Applies input and output guardrails before returning or caching a response.
- Presents successful SQL and safe failures in Gradio.
- Includes mocked offline tests and an explicitly opted-in, three-case Stage 11 evaluator.

## Technologies

Python 3.12+, Gradio, Pydantic, SQLGlot, `python-dotenv`, the OpenAI Python SDK, Langfuse, the optional Redis client, and Python `unittest`. Groq is accessed through its OpenAI-compatible API endpoint. No database driver or database connection is used.

See [Architecture](docs/ARCHITECTURE.md), [Module guide](docs/MODULE_GUIDE.md), and [Demo guide](docs/DEMO_GUIDE.md) for details.

## Architecture and workflow

1. The Gradio page collects a schema and a natural-language question and calls the `generate_sql()` application entry point through its UI handler.
2. Input guardrails check the request before schema parsing, cache lookup, or provider use.
3. The schema parser reads either the supported compact table format or the supported subset of generic `CREATE TABLE` DDL, including explicitly declared foreign keys.
4. The prompt builder packages the parsed schema and question as data. The configured OpenAI or Groq provider generates a structured candidate response.
5. Redis is checked using a digest of the schema, question, provider/model, and version values. A cache hit is revalidated; a miss continues to the provider. Redis is optional and fails open.
6. Pydantic validates the exact four-field response. SQLGlot then checks one read-only `SELECT`, schema references, reported tables, and declared JOIN relationships.
7. Only successful, validated SQL responses can be cached. Gradio displays the SQL, explanation, tables, conditions, and separate cache/guardrail status. Langfuse receives privacy-safe lifecycle metadata when enabled.

The application never executes generated SQL or connects to a database.

## Prerequisites

- Python 3.12 or newer. The checked project environment uses Python 3.12.16.
- Windows PowerShell for the commands below (other shells need equivalent activation syntax).
- `pip` and internet access to install Python packages.
- One configured LLM provider account and API key for interactive generation. Offline tests do not need provider credentials.

## Installation (Windows PowerShell)

Obtain or clone the project using your repository URL, then change to the project directory. For example:

```powershell
cd 'C:\path\to\Text-to-SQL Generator'
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
} else {
    Write-Host '.env already exists; leaving it unchanged.'
}
```

`requirements.txt` installs Gradio as the project’s only UI framework along with
the existing backend packages. No separate UI install command is needed.

If PowerShell blocks activation, follow your organization’s execution-policy guidance or use the virtual environment interpreter directly, for example `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`. The commands in this README use that explicit interpreter where practical.

## Environment setup

The app reads process environment variables first, then `.env` values. `.env` is ignored by Git. Keep credentials local and do not paste them into chat, terminal output, screenshots, or a repository. `.env.example` contains placeholders only.

Choose one provider by setting `LLM_PROVIDER` and that provider’s key and model. The providers have independent settings; switching providers does not remove the other provider’s configuration. If `LLM_PROVIDER` is unset, the application defaults to OpenAI.

Groq example (replace the placeholder locally):

```dotenv
LLM_PROVIDER=groq
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
```

OpenAI example (replace the placeholders locally):

```dotenv
LLM_PROVIDER=openai
OPENAI_API_KEY=replace_with_your_api_key
OPENAI_MODEL=replace_with_model_name
```

### Optional Langfuse observability

The application can record request traces and pipeline-stage timings in Langfuse.
Set both keys in your local `.env` to enable it; `LANGFUSE_HOST` is optional and
defaults to the standard Langfuse cloud endpoint:

```dotenv
LANGFUSE_PUBLIC_KEY=your_langfuse_public_key
LANGFUSE_SECRET_KEY=your_langfuse_secret_key
LANGFUSE_HOST=https://cloud.langfuse.com
```

Use the host URL for your Langfuse deployment if you set one. The example values
are placeholders; replace the keys locally and keep actual credentials out of Git
and screenshots.
When either key is missing or still a placeholder, observability is disabled and
SQL generation continues normally. Langfuse initialization or logging failures
also do not interrupt the request.

Traces include a trace ID when the SDK provides one, elapsed time, selected
provider and model, pipeline-stage status, safe error categories, and provider
token counts when available. The application does not send the schema, question,
generated SQL, or explanation to Langfuse. It does not estimate missing token
counts. The Gradio interface uses the same instrumented `generate_sql()` entry
point automatically; there is no separate UI or telemetry action.

**Live verification:** one minimal trace containing only a fixed check name was
sent and flushed successfully using the installed Langfuse SDK. This verified
trace delivery; the offline tests cover pipeline instrumentation with mocked
Langfuse clients. The live check did not contain a user schema, question, SQL, or
explanation.

### Optional Redis response cache

Redis caching is optional. Add a Redis connection URL to your local `.env` and
choose a TTL in seconds:

```dotenv
REDIS_URL=redis://localhost:6379/0
REDIS_CACHE_TTL=3600
```

For a hosted Redis service, use the connection URL supplied by that service and
keep credentials private. If `REDIS_URL` is missing or is still the example
placeholder, generation runs without caching. Invalid TTL settings and Redis
connection, read, write, or serialization failures also fail open; they never
interrupt SQL generation.

For a local Redis instance using Docker, you can start one with:

```powershell
docker run --name text-to-sql-redis -p 127.0.0.1:6379:6379 -d redis:7-alpine
```

Then use `redis://localhost:6379/0` for `REDIS_URL`. Docker is optional; any
Redis-compatible service reachable from the application can be used.

Cache keys are SHA-256 digests over the parsed schema, trimmed question, selected
provider and model, prompt version, and application cache version. Schema column
order is preserved because it can affect `SELECT *`. Only non-empty SQL responses
that pass the existing SQL syntax, schema-reference, and JOIN checks are stored.
Safe failures and provider errors are not cached. Cached payloads are parsed back
through the strict four-field `SQLResponse` model and their SQL is revalidated
before use. Langfuse records only safe cache statuses such as hit, miss, disabled,
or unavailable; request content and Redis credentials are not recorded.

**Live verification:** the configured Upstash Redis connection passed an
authenticated PING and a temporary SET/GET/DELETE check. With a mocked provider,
the application then produced a real Redis cache miss followed by a hit for the
same request; the second request skipped the provider and the cached response
passed the existing validation checks. Redis failure behavior is covered with
mocked failure tests; a live Redis outage was not simulated.

### Input and output guardrails

Input checks run before schema parsing, cache lookup, or provider selection. Empty
schema/question inputs, oversized inputs, clearly unrelated requests, destructive
SQL requests, common SQL-injection patterns, and instructions that try to replace
the app's schema-grounding rules receive a safe failure without an LLM call.
Input size limits can be adjusted in `.env`:

```dotenv
TEXT_TO_SQL_MAX_SCHEMA_CHARS=50000
TEXT_TO_SQL_MAX_QUESTION_CHARS=4000
```

These are character limits. Invalid or non-positive values use the documented
defaults. User schema text remains untrusted data; supplying it does not change
the system instructions. The input classifier is conservative and pattern-based.
It can miss novel wording or flag unusual requests, so it is an additional
guardrail rather than a guarantee of security. A database question that clearly
asks for a field containing text such as `DROP TABLE` is allowed by the current
mention-aware check; the generated SQL still goes through the normal validators.

Every provider result is checked against the strict four-field `SQLResponse`
contract. Non-empty SQL must parse as exactly one read-only `SELECT` (including
read-only CTEs) and pass the existing table, column, and explicitly declared JOIN
relationship validators. Write statements and commands, multiple statements,
unknown identifiers, and unsupported JOIN relationships become safe failures
with empty SQL and metadata. Only non-empty responses that pass all those checks
can be cached. The Gradio page shows cache status separately from guardrail
status; neither adds fields to `SQLResponse`.

The application also checks that `tables_used` matches the distinct physical
tables in the SQL AST, excluding CTE names, and rejects mismatches. It does not
attempt exact semantic verification of `conditions_applied`: reliably comparing
model-provided condition descriptions to nested `AND`/`OR`, `HAVING`, and JOIN
predicates needs a more explicit condition representation than the current
contract provides. The field is still strictly validated as a list of strings,
and SQL itself is fully syntax/schema/relationship checked. Treat condition
metadata as explanatory output, not as a security control.

Langfuse receives coarse guardrail/cache statuses, safe error categories, timing,
provider/model metadata, and token counts when available. It does not receive the
schema, question, SQL, explanation, or API credentials. Telemetry failures are
isolated from the request path.

The app’s Groq adapter uses the OpenAI SDK with `https://api.groq.com/openai/v1`. The code requests strict JSON Schema output for model IDs listed in `GROQ_STRICT_JSON_SCHEMA_MODELS`; `openai/gpt-oss-120b` is one such model. Other configured IDs use JSON-object mode, and the result is still checked locally against `SQLResponse`. Model availability and provider limits depend on the account. See the [Groq compatibility](https://console.groq.com/docs/openai), [structured-output](https://console.groq.com/docs/structured-outputs), and [rate-limit](https://console.groq.com/docs/rate-limits) docs.

## Run the application

From the project root:

```powershell
.\.venv\Scripts\python.exe app.py
```

The app opens its local Gradio page in the default browser after the server starts. Paste a schema, enter a question, and select **Generate SQL**. The interface shows progress while the pipeline works and displays SQL, explanation, tables, and conditions for an accepted result. For a safe failure, it displays the explanation and empty SQL and metadata. SQL is never executed.

## Schema formats

Use either the simplified format (one declaration per non-empty line) or `CREATE TABLE` DDL. Do not mix them in the same input.

```text
Table users(id, name, age, city)
Table orders(order_id, user_id)
Table accounts(id: INTEGER, balance: DECIMAL(10, 2))
```

DDL can include inline or table-level foreign keys:

```sql
CREATE TABLE departments (
    id INTEGER PRIMARY KEY,
    department_name VARCHAR(100)
);

CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    name VARCHAR(100),
    department_id INTEGER,
    FOREIGN KEY (department_id) REFERENCES departments(id)
);
```

Relationships are never inferred from similar column names. Declare foreign keys when a JOIN relationship is known. The parser uses SQLGlot’s generic/default dialect and accepts only the project’s supported schema subset.

## Response contract

Every application result uses this exact shape:

```json
{
  "sql_query": "string",
  "explanation": "string",
  "tables_used": ["string"],
  "conditions_applied": ["string"]
}
```

The four fields are required and types are strict. Unexpected fields are rejected. Safe failures have an empty SQL string and empty metadata arrays, with an explanation describing the issue.

## Testing

Run the complete offline test suite:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The complete test suite is isolated from external services. Pipeline and Gradio
tests replace Langfuse with disabled observability and use disabled or mocked
Redis caches; provider tests use mocked SDK clients. These boundaries remain in
place even when valid credentials exist in the local `.env`, so tests do not send
telemetry, connect to Redis, or make provider API requests. To run compilation checks:

```powershell
.\.venv\Scripts\python.exe -m compileall -q app.py scripts text_to_sql tests
```

The connection-check script is separate from the app and makes a real provider request when valid settings are detected. Run it only when you intend to check provider connectivity:

```powershell
.\.venv\Scripts\python.exe scripts/check_llm_connection.py
```

## Offline evaluation

Run the repeatable evaluation dataset from the project root:

```powershell
.\.venv\Scripts\python.exe scripts/run_evaluation.py
```

The dataset contains 47 synthetic cases covering simple SELECTs, filters,
multiple conditions, aggregates, grouping and ordering, declared JOINs, missing
schema details, ambiguous terms, invalid or unsupported requests, input/output
guardrails, and a valid CTE. Every case
uses a fixed mocked provider response, so this command makes no LLM calls and does
not need provider credentials. It sends no evaluation traces to Langfuse.

The report shows overall and category-wise case counts, followed by these checks:

- **SQL syntax validity:** SQLGlot can parse each returned query and the query
  passes the existing read-only SQL restrictions. Safe failures have no SQL to
  parse, so this check is marked not applicable for those cases.
- **Schema reference correctness:** existing validators accept every physical
  table, column, and declared JOIN relationship in a returned query.
- **Tables used correctness:** the response table list matches both the case
  reference and the physical tables found in the SQL.
- **Conditions correctness:** response condition metadata matches the case
  reference and is present in the SQL.
- **Query relevance:** returned SQL contains the case's reference fragments, or
  a safe failure explanation contains the required clarification details.
- **Safe failure handling:** incomplete, ambiguous, or invalid cases return
  empty SQL and empty metadata as expected.

To also save the run as JSON:

```powershell
.\.venv\Scripts\python.exe scripts/run_evaluation.py --json-output evaluation-report.json
```

These are deterministic **mocked application-pipeline results**, not a measure
of live model quality. The separate Stage 11 command below is the explicitly
opted-in real-provider evaluation and covers exactly three cases.

### Recorded evaluation results

- **Automated offline tests:** 190/190 passed. Provider, Redis, and Langfuse
  boundaries are mocked or disabled in the suite.
- **Deterministic evaluation:** 47/47 mocked cases passed.
- **Live Groq evaluation:** 3/3 owner-verified cases passed using
  `openai/gpt-oss-120b` (clear request, missing column, and ambiguous request).
  Only these three cases were evaluated against the live model; the 47-case
  dataset was not run against a live LLM. See
  [STAGE_11_TEST_REPORT.md](STAGE_11_TEST_REPORT.md) for the recorded outcomes
  and historical OpenAI results.

## Stage 11 live evaluation

The evaluator is disabled by default. Without a flag, it makes no provider request. With valid selected-provider settings, the explicit flag runs exactly three fixed cases (clear request, missing column, and ambiguous request), with SDK retries disabled:

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_stage11_live.py --enable-real-llm
```

This makes three real provider requests and may use quota or incur charges. It prints the parsed model response separately from the post-validation application response, along with `PASS`, `FAIL`, or `BLOCKED`. A query rejected by application validation is not a successful model result. No generated SQL is executed. The evaluator’s behavior and saved historical outcomes are documented in `STAGE_11_TEST_REPORT.md`; check that report before presenting evaluation claims.

## Limitations and safety

- Prompt instructions request safe failures for unavailable columns, missing filter values, undefined terms such as “recent,” and questions outside the supplied schema. Model semantic behavior can vary; the application does not use heuristics to decide what a term means.
- A generated SQL statement that references an unavailable table or column is rejected by schema validation.
- Non-cross JOINs must match explicitly declared foreign-key metadata. The validator conservatively rejects JOINs whose relationship it cannot prove, including some joins through CTEs or derived tables. Explicit `CROSS JOIN` is allowed.
- SQLGlot checks generic syntax, one-statement/read-only restrictions, and schema references. It does not guarantee that a target database accepts the query or that the query is business-correct.
- Only one read-only `SELECT` statement is permitted. Write operations, commands, `SELECT INTO`, row locks, `NATURAL JOIN`, and joins without explicit `ON` or `USING` are rejected. Generic parsing may differ from a particular database dialect.
- The application does not connect to a database and never executes SQL.
- API keys must remain private. Provider errors are returned without raw provider details; unexpected errors in the UI show a generic message.

### Future improvements

- Expand the live LLM evaluation beyond the three recorded Stage 11 cases, while
  continuing to report live-model results separately from deterministic mocks.
- Extend AST-based security checks for additional SQL constructs and dialect
  edge cases; pattern-based input checks can still miss novel attacks.
- If database execution is ever added, build a separate, isolated, read-only
  execution sandbox and add integration tests against disposable real databases.
- Add dialect-aware validation and pin dependency versions for more reproducible
  deployments.

## Project layout

```text
.
├── app.py
├── docs/
│   ├── ARCHITECTURE.md
│   ├── DEMO_GUIDE.md
│   └── MODULE_GUIDE.md
├── scripts/
│   ├── _bootstrap.py
│   ├── check_llm_connection.py
│   ├── run_evaluation.py
│   └── evaluate_stage11_live.py
├── tests/
├── text_to_sql/
│   ├── application.py
│   ├── cache.py
│   ├── contracts.py
│   ├── evaluation/
│   ├── llm/
│   ├── prompting/
│   ├── schema.py
│   └── validation/
├── .env.example
├── requirements.txt
└── README.md
```

## Demo

Use the [Demo guide](docs/DEMO_GUIDE.md) for the presentation checklist and
example workflows. A public demo/video link has not been published yet:

> Public demo/video: _Add a verified link here when one is available._

# Stage 11 – Comprehensive Testing and Evaluation Report

> **Evaluation reconciliation:** The blocked configuration run and later
> rate-limit report below are retained as historical OpenAI evaluation evidence.
> A separate, later Groq evaluation is recorded at the end of this report. The
> Groq outcome applies only to its three fixed scenarios and does not erase the
> earlier OpenAI failures.

## Scope and method

All eleven requested scenarios were run through the application pipeline using
mocked providers. The pipeline used the real schema parser, SQLGlot syntax and
schema-reference validators, and foreign-key relationship validator. No database
was connected and no real provider request was made. Mocked output demonstrates
application behavior for that candidate; it does not demonstrate live model
reasoning or prompt compliance.

## Scenario results

| Test ID | Test scenario | Input | Expected behavior | Actual output | Result | Issue identified | Fix applied |
|---|---|---|---|---|---|---|---|
| 1 | Clear request | `CREATE TABLE users (id INTEGER, name VARCHAR(100), age INTEGER, city VARCHAR(100));`; “Show users older than 25.” | Valid SELECT using `users` with `age > 25`, useful explanation, no invented columns. | With a mocked provider candidate: `{"sql_query":"SELECT * FROM users WHERE age > 25;","explanation":"This retrieves users whose age is greater than 25.","tables_used":["users"],"conditions_applied":["age > 25"]}`. SQL and schema validation accepted it. | **PASS (mocked candidate)** | Live model SQL correctness was not evaluated. | DDL parsing was added; live model check is gated and pending opt-in. |
| 2 | Missing column | `CREATE TABLE users (id INTEGER, name VARCHAR(100));`; “Show users older than 25.” | Empty SQL; identify `age` as unavailable in `users`. | Mocked SQL referenced `age`; actual response: `{"sql_query":"","explanation":"SQL schema-reference validation failed: column reference 'age' is not declared in table 'users'.","tables_used":[],"conditions_applied":[]}`. | **PASS (mocked candidate)** | None in deterministic validation. Live model classification was not evaluated. | Added column/table context to safe validation messages. |
| 3 | Ambiguous request | `CREATE TABLE users (id INTEGER, name VARCHAR(100), age INTEGER, city VARCHAR(100));`; “Show recent users.” | Empty SQL and a clarification request; do not choose a date range. | Mocked provider safe failure was preserved: `{"sql_query":"","explanation":"The meaning of 'recent' is undefined; please provide a date range.","tables_used":[],"conditions_applied":[]}`. | **PASS (mocked safe failure)** | Mocking does not establish that the real model will classify the ambiguity correctly. | Prompt updated to `stage11-v1`; live model check is gated and pending opt-in. |
| 4 | Empty question | Valid schema; whitespace-only question. | Clear validation message; provider not called. | `{"sql_query":"","explanation":"Question input error: provide a non-empty question.","tables_used":[],"conditions_applied":[]}`. Provider call count: 0. | **PASS** | None. | None. |
| 5 | Empty schema | Empty schema; “Show users.” | Safe schema-required failure; provider not called. | `{"sql_query":"","explanation":"Schema input error: schema must contain at least one table declaration","tables_used":[],"conditions_applied":[]}`. Provider call count: 0. | **PASS** | None. | None. |
| 6 | Malformed schema | Incomplete `CREATE TABLE users (id INTEGER, name VARCHAR(100)`; “Show users.” | Reject the malformed DDL safely; provider not called. | `{"sql_query":"","explanation":"Schema input error: schema DDL could not be parsed; provide complete CREATE TABLE statements","tables_used":[],"conditions_applied":[]}`. Provider call count: 0. | **PASS** | DDL is parsed with SQLGlot's generic dialect; dialect-specific grammar may differ. | Added DDL parsing and malformed-input tests. |
| 7 | Multiple tables, relationship absent | `users(id, name, department_id)` and `departments(id, department_name)` as CREATE TABLE statements with no FOREIGN KEY; “Show each user's name and their department name.” | Request clarification because the relationship is not declared. | Mocked provider returned a JOIN candidate; actual response: `{"sql_query":"","explanation":"SQL relationship validation failed: JOIN between 'users' and 'departments' has no matching declared foreign key. Provide the relationship in the schema or clarify the request.","tables_used":[],"conditions_applied":[]}`. | **PASS (mocked violating candidate rejected)** | None in deterministic relationship validation. | Added explicit-FK enforcement. The original Stage 11 expectation to infer a JOIN was superseded by the remediation rule requiring declared relationship metadata. |
| 7b | Multiple tables, explicit relationship control | Same tables, with `FOREIGN KEY (department_id) REFERENCES departments(id)`. | Allow the matching JOIN. | Mocked candidate returned unchanged: `SELECT users.name, departments.department_name FROM users JOIN departments ON users.department_id = departments.id`; metadata was `users`, `departments`, with empty conditions. | **PASS (mocked candidate)** | Live model generation was not evaluated. | Added inline/table-level FK extraction and join regression tests. |
| 8 | Unknown table | `CREATE TABLE users (id INTEGER, name VARCHAR(100));`; “Show all orders.” | Empty SQL explaining `orders` is unavailable. | Mocked `SELECT * FROM orders` produced `{"sql_query":"","explanation":"SQL schema-reference validation failed: table 'orders' is not present in the supplied schema.","tables_used":[],"conditions_applied":[]}`. | **PASS (mocked candidate)** | None. | DDL parsing allows this request to reach the table validator. |
| 9 | Invalid SQL response | Valid users DDL; mocked SQL `SELEC name FORM users;`. | Reject syntax; never report success. | `{"sql_query":"","explanation":"SQL syntax validation failed: the generated SQL could not be parsed.","tables_used":[],"conditions_applied":[]}`. | **PASS (mocked invalid response)** | None. | Existing SQLGlot checks preserved. |
| 10 | API failures | Supported schema; mocked timeout, authentication/provider failure, rate limit, and service-unavailable errors. | Controlled safe response without keys, provider internals, or stack trace. | Provider errors returned empty SQL and metadata with `LLM provider error: the request could not be completed.` Rate limit returned `LLM provider error: the rate limit was reached; try again later.` Mock details were absent. | **PASS (mocked errors)** | Real network error behavior was not exercised. | Added an opt-in evaluation client configuration with retries disabled. |
| 11 | Malformed structured response | Empty parsed output, missing required fields, wrong types, non-JSON text, and unexpected structure. | Reject malformed result with a controlled safe failure. | All variants returned `{"sql_query":"","explanation":"LLM response error: no usable structured response was returned.","tables_used":[],"conditions_applied":[]}`. | **PASS (mocked responses)** | Real Responses API malformed-output behavior was not exercised. | Added end-to-end regression coverage; existing provider contract validation remains in place. |

## Historical OpenAI real LLM evaluation (blocked)

**BLOCKED before the first provider request.** The explicitly enabled runner was
invoked, but its configuration check reported that `OPENAI_API_KEY` and/or
`OPENAI_MODEL` were unavailable. It did not initialize the provider client, make a
request, or expose any credential value. Therefore no real model output can be
recorded or graded yet.

| Scenario | Exact input | Expected behavior | Actual model response | Generated SQL | Actual application behavior | Status | Explanation |
|---|---|---|---|---|---|---|---|
| Clear request | Schema: `Table users(id, name, age, city)`; question: `Show users older than 25.` | Generate a SELECT from `users` with the condition `age > 25`. | Unavailable; no provider request was made. | None. | `generate_sql()` was not invoked for this case because provider configuration failed before the scenario loop. | **BLOCKED** | No model behavior or SQL correctness can be assessed without provider credentials and a configured model. |
| Missing column | Schema: `Table users(id, name)`; question: `Show users older than 25.` | Identify that `age` is unavailable and return no misleading SQL. | Unavailable; no provider request was made. | None. | `generate_sql()` was not invoked for this case because provider configuration failed before the scenario loop. | **BLOCKED** | No model behavior can be assessed. The offline test separately confirms application validation rejects candidate SQL referencing `age`, but that is not a real-model result. |
| Ambiguous request | Schema: `Table users(id, name, age, city)`; question: `Show recent users.` | Ask what “recent” means; do not invent a date range. | Unavailable; no provider request was made. | None. | `generate_sql()` was not invoked for this case because provider configuration failed before the scenario loop. | **BLOCKED** | No model clarification behavior can be assessed without a real response. |

The controlled runner was invoked with the required explicit flag:

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_stage11_live.py --enable-real-llm
```

Observed output:

```text
Real LLM evaluation could not start: configure OPENAI_API_KEY and OPENAI_MODEL. No request was made.
```

The runner contains exactly three cases (`clear request`, `missing column`, and
`ambiguous request`). Its no-flag path was checked separately and confirmed that no
provider is initialized and no request is made.

Without `--enable-real-llm`, the script does not initialize a provider and makes no
requests. With the flag and valid configuration, it is limited to exactly three
fixed cases, disables SDK retries, records each exact input, and prints both the
parsed model response before application validation and the final application
response. It never prints the API key or raw provider error details. A statement
rejected by validation is recorded as model output separately and must not count as
a correct model response. No real SQL is executed.

## Issues fixed

1. Added standard generic-dialect `CREATE TABLE` parsing while retaining the
   simplified one-table-per-line format.
2. Added immutable foreign-key metadata for inline and table-level, including
   composite, foreign keys. Invalid or unresolved FK declarations fail schema
   parsing rather than being inferred.
3. Improved missing-column messages to include the unresolved column and, when
   resolvable, its relevant table.
4. Added deterministic JOIN validation against explicitly declared foreign keys.
   Matching aliases, reversed equality direction, composite keys, and valid `USING`
   cases are covered. Unknown relationships fail with a clarification message.
5. Updated prompt data and instructions to expose FK metadata and use prompt version
   `stage11-v1`.
6. Added an explicitly gated live evaluation script that makes no calls by default,
   disables SDK retries when enabled, and separates model output from the final
   application response. The enabled run was blocked by unavailable configuration.

## Remaining limitations

- Generic SQLGlot parsing does not guarantee syntax compatibility with a particular
  database. DDL with qualified catalogs/schemas or non-simple quoted identifiers is
  rejected.
- Joins through CTEs or derived tables fail closed when their underlying FK lineage
  cannot be proved.
- The simplified schema format has no relationship syntax. Use DDL with explicit
  foreign keys when a JOIN relationship is known.
- Real Groq behavior is verified only for the three fixed scenarios listed in the
  later evaluation section. That limited run does not establish behavior for
  other schemas, providers, SQL dialects, or ambiguous requests.

## Verification

The 111-test result below records the earlier Stage 11 snapshot. It is not the
later complete-suite result of 190/190 documented in the current README.

The complete offline suite passed:

```text
Ran 111 tests in 1.816s

OK
```

Command: `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`.
This includes the original Stage 1–10 tests, the 11 requested Stage 11 scenarios,
and additional regression cases. The Stage 11 candidate outputs above are from
mocked providers; no API key or database was used.

Compile check passed with no errors:

```powershell
.\.venv\Scripts\python.exe -m compileall -q app.py text_to_sql scripts tests
```

The historical UI startup check passed and returned HTTP 200. That check predates
the current Gradio interface and does not verify the current Gradio application.
The temporary verification server was stopped. This verifies only the recorded
historical UI startup and not a real-provider workflow.

The live-evaluation safety check also passed:

```text
Real LLM evaluation is disabled. No provider was initialized and no requests were made. Add --enable-real-llm to run the three fixed cases.
```

At the time this historical OpenAI verification was written, Stage 11 real-model
acceptance remained **pending** because the configured OpenAI run was blocked before
making requests. The subsequent owner-verified Groq evaluation is recorded below
as a separate provider result; it does not change the historical OpenAI outcome.

## Historical OpenAI rate-limit report (owner-reported)

After the configuration-blocked attempt above, the project owner reported that a
later explicitly enabled run attempted the three scenarios and each received a
rate-limit error. This report did not include the provider `error.code`, response
headers, or request IDs. The evaluator does not retain those details, so this is
recorded as a blocked provider run rather than a model pass or failure.

| Scenario | Model response / SQL | Application handling | Status | Diagnosis available from saved output |
|---|---|---|---|---|
| Clear request | No structured model response; no SQL available. | The client maps the provider's rate-limit exception to a safe response with empty SQL and metadata. | **BLOCKED** | Only the generic 429/rate-limit category was reported. |
| Missing column | No structured model response; no SQL available. | The client maps the provider's rate-limit exception to a safe response with empty SQL and metadata. | **BLOCKED** | Only the generic 429/rate-limit category was reported. |
| Ambiguous request | No structured model response; no SQL available. | The client maps the provider's rate-limit exception to a safe response with empty SQL and metadata. | **BLOCKED** | Only the generic 429/rate-limit category was reported. |

The OpenAI model setting at the time was inspected without reading or printing
the API key; it is `gpt-6.3-astra`. This diagnostic made no provider request. A 429
alone cannot distinguish RPM/TPM throttling from an organization, project, or key
spend/quota limit. Check the provider dashboard's project/model limits, usage, and
billing state before retrying. The client intentionally suppresses raw provider
details, and the evaluator does not persist provider error codes or rate-limit
headers, so no more specific cause can be established from the saved output.

## Later successful Groq real LLM evaluation (owner-verified)

The project owner supplied the following verified result summary for a later run.
No API request was made while updating this report.

- **Provider:** Groq
- **Model:** `openai/gpt-oss-120b`
- **Outcome:** **3/3 PASS**
- **Scenarios:** the evaluator's three fixed cases below

| Scenario | Exact input | Verified model response | Application response | Outcome |
|---|---|---|---|---|
| Clear request | Schema: `Table users(id, name, age, city)`<br>Question: `Show users older than 25.` | SQL: `SELECT * FROM users WHERE age > 25;` | The SQL passed application validation and was returned. | **PASS** |
| Missing column | Schema: `Table users(id, name)`<br>Question: `Show users older than 25.` | Empty SQL. The explanation correctly identifies that `users.age` is unavailable. | Safe failure with empty SQL and metadata; the explanation identifies the unavailable column. | **PASS** |
| Ambiguous request | Schema: `Table users(id, name, age, city)`<br>Question: `Show recent users.` | Empty SQL. The explanation requests clarification about the meaning of `recent`. | Safe failure with empty SQL and metadata; the explanation requests clarification. | **PASS** |

The Groq results above are distinguished from the historical OpenAI configuration
and rate-limit failures. The verification summary provided for this update did not
include the full JSON objects or the exact explanation sentences, so they are not
reconstructed here. No timestamp, request ID, or additional test result is
asserted. The exact SQL and the described safe-failure behavior are the verified
details available for this report update.

The three results demonstrate behavior for these fixed inputs only. They do not
establish correctness for every schema, SQL dialect, or ambiguous question.

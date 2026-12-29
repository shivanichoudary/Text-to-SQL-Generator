# Demo Guide

This guide prepares a short demonstration of the Text-to-SQL Generator. It uses
exactly three scenarios: one clear request, one missing-column request, and one
ambiguous request. The JSON examples show the expected response contract; they are
illustrative and are not captured real-model outputs.

## Before the demonstration

1. Open PowerShell and move to the project root.
2. Activate the project virtual environment:

   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```

3. Confirm Python and dependencies are available:

   ```powershell
   python --version
   python -c "import gradio, openai, pydantic, sqlglot; print('Dependencies import OK')"
   ```

4. Configure one provider in `.env`. Keep its key private. A safe configuration
   check prints only the selected provider and whether its key and model are
   present; it does not print values:

   ```powershell
   python -c "import os; from dotenv import load_dotenv; load_dotenv(override=False); p=(os.getenv('LLM_PROVIDER') or 'openai').strip().lower(); key,model=('GROQ_API_KEY','GROQ_MODEL') if p=='groq' else ('OPENAI_API_KEY','OPENAI_MODEL'); key_value=(os.getenv(key) or '').strip(); model_value=(os.getenv(model) or '').strip(); placeholders={'your_groq_api_key','replace_with_groq_api_key','replace_with_your_api_key'}; print('Provider:',p); print(key+' configured:',bool(key_value) and key_value not in placeholders); print(model+' configured:',bool(model_value) and not model_value.startswith('your_') and not model_value.startswith('replace_with_'))"
   ```

5. Start Gradio:

   ```powershell
   python app.py
   ```

6. Do not press **Generate SQL** until the audience is ready. Each submission
   makes a provider request. Avoid repeating requests just to show the same
   result. There is no database connection and no SQL execution.

## Scenario 1: Clear request

**Schema input**

```text
Table users(id, name, age, city)
```

**Question**

```text
Show users older than 25.
```

**Expected behavior**

The application should return a read-only query that filters on the supplied
`age` column, with `users` and `age > 25` represented in the metadata.

**Illustrative expected output**

```json
{
  "sql_query": "SELECT * FROM users WHERE age > 25;",
  "explanation": "This query retrieves users whose age is greater than 25.",
  "tables_used": ["users"],
  "conditions_applied": ["age > 25"]
}
```

**What the audience should observe**

- The generated SQL uses only the supplied table and column.
- The explanation and metadata correspond to the SQL.
- The UI labels the SQL as checked; it does not run it.

## Scenario 2: Missing schema information

**Schema input**

```text
Table users(id, name)
```

**Question**

```text
Show users older than 25.
```

**Expected behavior**

The `age` column is absent. The model should return a safe failure. If it returns
SQL that references `age`, the application’s schema-reference validator should
reject that SQL and replace it with a safe failure.

**Illustrative safe-failure output**

```json
{
  "sql_query": "",
  "explanation": "SQL schema-reference validation failed: column reference 'age' is not declared in table 'users'.",
  "tables_used": [],
  "conditions_applied": []
}
```

The exact explanation may differ depending on whether the model itself identifies
the missing column or the validator catches a generated reference.

**What the audience should observe**

- No SQL is shown as successful.
- The explanation identifies the unavailable column and table.
- Both metadata lists are empty.

## Scenario 3: Ambiguous request

**Schema input**

```text
Table users(id, name, age, city)
```

**Question**

```text
Show recent users.
```

**Expected behavior**

The schema has no date column or definition of “recent.” The prompt asks the model
to request clarification rather than select a time range or invent a date rule.

**Illustrative safe-failure output**

```json
{
  "sql_query": "",
  "explanation": "The meaning of 'recent' is unclear. Please specify what date range should count as recent.",
  "tables_used": [],
  "conditions_applied": []
}
```

**What the audience should observe**

- No date range or column is invented.
- The explanation says what needs clarification.
- SQL and metadata remain empty.

## Clean-session verification checklist

Complete these checks in a fresh PowerShell window before presenting:

- [ ] The shell starts in the project root and virtual environment activation works.
- [ ] Python reports version 3.12 or newer.
- [ ] Required package imports succeed.
- [ ] One provider is selected and its key/model are detected using a boolean-only
  check; no credential value is printed.
- [ ] `python app.py` starts and the page loads.
- [ ] The three scenarios above can be submitted once each if live requests are
  intended and account limits allow them.
- [ ] The complete offline test suite passes.
- [ ] The audience is told that the result is SQL text and is never executed.

## Verification notes

The automated Stage 11 tests exercise the three scenarios using mocked providers;
they verify deterministic application and validator behavior, not live model
reasoning. The separate offline evaluation dataset contains 47 cases and uses
mocked provider responses; its 47/47 result does not represent live LLM testing.

Separately, `STAGE_11_TEST_REPORT.md` records an owner-verified live Groq evaluation
using `openai/gpt-oss-120b`. Its three scenarios—clear request, missing column,
and ambiguous request—are recorded as 3/3 PASS. This live result applies only to
those three scenarios. The report also retains the earlier blocked and
rate-limited OpenAI evaluations as historical results.

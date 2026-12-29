"""Make a small structured-output request to verify local LLM configuration."""

import sys

if __package__:
    from scripts._bootstrap import ensure_project_root_on_path
else:
    from _bootstrap import ensure_project_root_on_path

ensure_project_root_on_path()

from text_to_sql.llm.client import LLMClientError
from text_to_sql.llm.provider_factory import provider_from_env


def main() -> int:
    try:
        provider = provider_from_env()
        response = provider.parse_response(
            instructions=(
                "This is only a connectivity check. Return a SQLResponse with an "
                "empty sql_query, a brief success explanation, and empty arrays. "
                "Do not generate SQL."
            ),
            input_text="Return the requested connectivity-check object.",
        )
    except LLMClientError as error:
        print(f"LLM connectivity check failed: {error}")
        return 1

    if response.sql_query or response.tables_used or response.conditions_applied:
        print("LLM connectivity check failed: response content was unexpected.")
        return 1

    print("LLM connectivity check passed; structured response validated.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

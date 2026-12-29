"""Pydantic response contract for generated SQL results."""

from pydantic import BaseModel, ConfigDict, field_validator


class SQLResponse(BaseModel):
    """The exact structured response required by the assignment."""

    model_config = ConfigDict(strict=True, extra="forbid")

    sql_query: str
    explanation: str
    tables_used: list[str]
    conditions_applied: list[str]

    @field_validator("explanation")
    @classmethod
    def explanation_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("explanation must not be empty or whitespace only")
        return value

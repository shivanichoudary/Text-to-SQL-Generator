"""Shared error type for controlled SQL validation failures."""


class SQLValidationError(ValueError):
    """Raised when generated SQL fails syntax, safety, or schema checks."""

"""LLM error types (mapped to HTTP status codes in api/errors.py)."""


class LLMError(Exception):
    """Base class for every LLM error."""


class LLMUnavailableError(LLMError):
    """Provider cannot be used (CLI missing, not logged in, ...)."""


class LLMTimeoutError(LLMError):
    """Provider did not answer in time."""


class LLMQuotaError(LLMError):
    """SQUAFIX's own daily call limit was reached."""


class LLMResponseError(LLMError):
    """Provider answered, but with an error or an unreadable response."""

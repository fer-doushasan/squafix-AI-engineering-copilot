"""Map domain errors to clean HTTP responses (no stack traces to clients)."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from squafix.llm.errors import (
    LLMError,
    LLMQuotaError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from squafix.permissions.errors import (
    ActionMismatchError,
    ApprovalError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalNotRequiredError,
    ApprovalRequiredError,
    ApprovalStateError,
    UnsupportedActionError,
)
from squafix.workspace.errors import (
    AccessDeniedError,
    FileTooLargeError,
    NotTextFileError,
    PathNotFoundError,
    StaleFileError,
    WorkspaceError,
    WorkspaceNotApprovedError,
)

# Order matters: first matching class wins (subclasses before base classes).
STATUS_BY_ERROR: tuple[tuple[type[Exception], int], ...] = (
    # workspace
    (AccessDeniedError, 403),
    (WorkspaceNotApprovedError, 403),
    (PathNotFoundError, 404),
    (FileTooLargeError, 413),
    (NotTextFileError, 415),
    (StaleFileError, 409),
    (WorkspaceError, 400),
    # approvals
    (ApprovalNotFoundError, 404),
    (ApprovalRequiredError, 403),
    (ApprovalStateError, 409),
    (ActionMismatchError, 409),
    (ApprovalExpiredError, 410),
    (ApprovalNotRequiredError, 400),
    (UnsupportedActionError, 400),
    (ApprovalError, 400),
    # llm
    (LLMQuotaError, 429),
    (LLMUnavailableError, 503),
    (LLMTimeoutError, 504),
    (LLMResponseError, 502),
    (LLMError, 502),
)


def status_for(exc: Exception) -> int:
    for error_type, status in STATUS_BY_ERROR:
        if isinstance(exc, error_type):
            return status
    return 400


async def domain_error_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=status_for(exc),
        content={"error": type(exc).__name__, "detail": str(exc)},
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(WorkspaceError, domain_error_handler)
    app.add_exception_handler(ApprovalError, domain_error_handler)
    app.add_exception_handler(LLMError, domain_error_handler)

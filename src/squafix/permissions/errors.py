"""Approval error types."""


class ApprovalError(Exception):
    """Base class for every approval error."""


class ApprovalNotFoundError(ApprovalError):
    """No approval request with this id."""


class ApprovalStateError(ApprovalError):
    """Operation not allowed in the request's current status (e.g. approve twice)."""


class ApprovalExpiredError(ApprovalError):
    """The approval expired before it was used."""


class ActionMismatchError(ApprovalError):
    """The action being executed is not the one that was approved."""


class ApprovalRequiredError(ApprovalError):
    """A write/execute action was attempted without an approval id."""


class ApprovalNotRequiredError(ApprovalError):
    """READ actions never need approval; creating one is a caller mistake."""


class UnsupportedActionError(ApprovalError):
    """No executor exists for this action kind (or its payload is malformed)."""

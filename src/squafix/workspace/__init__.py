"""Safe, read-only access to approved workspace folders."""

from squafix.workspace.errors import (
    AccessDeniedError,
    FileTooLargeError,
    NotTextFileError,
    PathNotFoundError,
    StaleFileError,
    WorkspaceError,
    WorkspaceNotApprovedError,
)
from squafix.workspace.guard import WorkspaceGuard
from squafix.workspace.policy import AccessPolicy
from squafix.workspace.reader import (
    DirEntry,
    FileContent,
    SearchMatch,
    SearchResult,
    WalkResult,
    WorkspaceReader,
    open_workspace,
)

__all__ = [
    "AccessDeniedError",
    "AccessPolicy",
    "DirEntry",
    "FileContent",
    "FileTooLargeError",
    "NotTextFileError",
    "PathNotFoundError",
    "StaleFileError",
    "SearchMatch",
    "SearchResult",
    "WalkResult",
    "WorkspaceError",
    "WorkspaceGuard",
    "WorkspaceNotApprovedError",
    "WorkspaceReader",
    "open_workspace",
]

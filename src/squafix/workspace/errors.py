"""Workspace error types. Messages never include file contents."""


class WorkspaceError(Exception):
    """Base class for every workspace error."""


class WorkspaceNotApprovedError(WorkspaceError):
    """The requested root folder is not in the approved list."""


class PathNotFoundError(WorkspaceError):
    """Path (or workspace id) does not exist."""


class AccessDeniedError(WorkspaceError):
    """Path is outside the workspace, ignored, or looks like a secret."""


class FileTooLargeError(WorkspaceError):
    """File is bigger than the configured size limit."""


class NotTextFileError(WorkspaceError):
    """File is binary or not valid UTF-8 text."""


class StaleFileError(WorkspaceError):
    """File changed after the write was proposed; the approved diff is outdated."""

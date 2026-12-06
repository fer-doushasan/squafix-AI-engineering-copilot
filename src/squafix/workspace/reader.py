"""Read-only workspace operations. Every call is audited."""

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.core.logging import get_logger
from squafix.workspace.errors import (
    AccessDeniedError,
    FileTooLargeError,
    NotTextFileError,
    WorkspaceError,
    WorkspaceNotApprovedError,
)
from squafix.workspace.guard import WorkspaceGuard
from squafix.workspace.policy import AccessPolicy

logger = get_logger(__name__)
T = TypeVar("T")

BINARY_SNIFF_BYTES = 8192


class FileContent(BaseModel):
    path: str  # workspace-relative
    size_bytes: int
    line_count: int
    content: str


class DirEntry(BaseModel):
    name: str
    path: str  # workspace-relative
    is_dir: bool
    size_bytes: int | None = None  # None for directories


class WalkResult(BaseModel):
    entries: list[DirEntry]  # every visible file and folder, sorted by path
    hidden_count: int  # entries skipped by the guard (ignored, secret, escaping)
    truncated: bool  # True if max_entries was reached


class SearchMatch(BaseModel):
    path: str
    line: int
    text: str  # the matching line, trimmed


class SearchResult(BaseModel):
    matches: list[SearchMatch]
    files_scanned: int
    truncated: bool  # True if max_results was reached


class WorkspaceReader:
    """The ONLY way SQUAFIX reads user files. There are no write methods."""

    def __init__(self, guard: WorkspaceGuard, audit: AuditLogger) -> None:
        self.guard = guard
        self.audit = audit

    @property
    def root(self) -> Path:
        return self.guard.root

    def read_text(self, path: str | Path) -> FileContent:
        return self._audited("workspace.read_file", path, lambda: self._read_text(path))

    def list_dir(self, path: str | Path = ".") -> list[DirEntry]:
        return self._audited("workspace.list_dir", path, lambda: self._list_dir(path))

    def walk(self, max_entries: int = 5_000) -> WalkResult:
        """Recursively list the whole workspace (one audit event, not one per folder)."""
        return self._audited("workspace.walk", ".", lambda: self._walk(max_entries))

    def search(self, query: str, max_results: int = 50, max_files: int = 5_000) -> SearchResult:
        """Case-insensitive text search over visible text files (one audit event in total).

        Every file goes through the same guard as read_text: secret, ignored, binary,
        oversized and escaping files are skipped silently.
        """
        return self._audited("workspace.search", ".", lambda: self._search(query, max_results, max_files))

    # --- internals -------------------------------------------------------

    def _search(self, query: str, max_results: int, max_files: int) -> SearchResult:
        needle = query.lower()
        if not needle.strip():
            raise WorkspaceError("search query is empty")
        matches: list[SearchMatch] = []
        scanned = 0
        for entry in self._walk(max_files).entries:
            if entry.is_dir:
                continue
            try:
                file = self._read_text(entry.path)
            except (WorkspaceError, OSError):
                continue  # secret / binary / too large / vanished: not searchable
            scanned += 1
            for number, line in enumerate(file.content.splitlines(), start=1):
                if needle in line.lower():
                    matches.append(SearchMatch(path=file.path, line=number, text=line.strip()[:200]))
                    if len(matches) >= max_results:
                        return SearchResult(matches=matches, files_scanned=scanned, truncated=True)
        return SearchResult(matches=matches, files_scanned=scanned, truncated=False)


    def _audited(self, action: str, path: str | Path, operation: Callable[[], T]) -> T:
        target = str(path)
        try:
            result = operation()
        except AccessDeniedError as exc:
            self.audit.record(action, target, "denied", str(exc))
            raise
        except WorkspaceError as exc:
            self.audit.record(action, target, "error", str(exc))
            raise
        except OSError as exc:
            # e.g. permission denied by the OS — report without leaking details.
            self.audit.record(action, target, "error", exc.__class__.__name__)
            raise WorkspaceError(f"cannot access {target}: {exc.__class__.__name__}") from None
        self.audit.record(action, target, "allowed")
        return result

    def _read_text(self, path: str | Path) -> FileContent:
        real = self.guard.resolve(path)
        if not real.is_file():
            raise WorkspaceError(f"not a regular file: {path}")

        limit = self.guard.policy.max_file_bytes
        with real.open("rb") as fh:
            data = fh.read(limit + 1)  # read at most limit+1: size check can't be raced
        if len(data) > limit:
            raise FileTooLargeError(f"file exceeds {limit} bytes: {path}")
        if b"\x00" in data[:BINARY_SNIFF_BYTES]:
            raise NotTextFileError(f"binary file: {path}")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise NotTextFileError(f"not valid UTF-8 text: {path}") from None

        return FileContent(
            path=self.guard.relative(real),
            size_bytes=len(data),
            line_count=len(text.splitlines()),
            content=text,
        )

    def _list_dir(self, path: str | Path) -> list[DirEntry]:
        real = self.guard.resolve(path)
        if not real.is_dir():
            raise WorkspaceError(f"not a directory: {path}")

        entries: list[DirEntry] = []
        for child in real.iterdir():
            try:
                child_real = self.guard.resolve(child)
            except WorkspaceError:
                continue  # hidden: ignored, secret, outside, or broken link
            is_dir = child_real.is_dir()
            entries.append(
                DirEntry(
                    name=child.name,
                    path=self.guard.relative(real / child.name),
                    is_dir=is_dir,
                    size_bytes=None if is_dir else child_real.stat().st_size,
                )
            )
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries


    def _walk(self, max_entries: int) -> WalkResult:
        entries: list[DirEntry] = []
        hidden = 0
        visited: set[Path] = {self.root}  # real dirs already queued (stops symlink loops)
        pending: list[Path] = [self.root]

        while pending:
            current = pending.pop()
            for child in sorted(current.iterdir(), key=lambda p: p.name):
                try:
                    child_real = self.guard.resolve(child)
                except WorkspaceError:
                    hidden += 1
                    continue
                if len(entries) >= max_entries:
                    return WalkResult(entries=_sorted(entries), hidden_count=hidden, truncated=True)

                is_dir = child_real.is_dir()
                entries.append(
                    DirEntry(
                        name=child.name,
                        path=self.guard.relative(current / child.name),
                        is_dir=is_dir,
                        size_bytes=None if is_dir else child_real.stat().st_size,
                    )
                )
                if is_dir and child_real not in visited:
                    visited.add(child_real)
                    pending.append(child_real)

        return WalkResult(entries=_sorted(entries), hidden_count=hidden, truncated=False)


def _sorted(entries: list[DirEntry]) -> list[DirEntry]:
    return sorted(entries, key=lambda e: e.path)


def open_workspace(root: str | Path, settings: Settings) -> WorkspaceReader:
    """Open a reader for `root` only if it is in settings.workspace_roots."""
    requested = Path(root).expanduser().resolve()
    approved = {Path(r).expanduser().resolve() for r in settings.workspace_roots}
    audit = AuditLogger(settings.audit_log_path)

    if requested not in approved:
        audit.record("workspace.open", str(root), "denied", "root not in approved list")
        raise WorkspaceNotApprovedError(f"workspace root is not approved: {root}")

    guard = WorkspaceGuard(requested, AccessPolicy(max_file_bytes=settings.max_file_bytes))
    audit.record("workspace.open", str(requested), "allowed")
    logger.info("workspace opened: %s", requested)
    return WorkspaceReader(guard, audit)

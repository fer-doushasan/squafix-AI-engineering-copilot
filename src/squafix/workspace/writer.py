"""Approved file writes: the first (and only) way SQUAFIX changes user files.

Flow:
    propose()  -> creates a PENDING approval + shows a diff. Writes nothing.
    (user approves via /approvals/{id}/approve)
    apply()    -> stale check -> consume approval -> backup -> atomic write.
"""

import difflib
import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from squafix.core.audit import AuditLogger
from squafix.core.logging import get_logger
from squafix.permissions import (
    ActionMismatchError,
    ApprovalError,
    ApprovalRequest,
    ApprovalService,
    PermissionLevel,
    ProposedAction,
    UnsupportedActionError,
)
from squafix.workspace.errors import (
    AccessDeniedError,
    FileTooLargeError,
    NotTextFileError,
    StaleFileError,
    WorkspaceError,
)
from squafix.workspace.guard import WorkspaceGuard

logger = get_logger(__name__)

FILE_WRITE_KIND = "file.write"


class FileWritePayload(BaseModel):
    """What a file.write approval must contain."""

    model_config = ConfigDict(extra="forbid")

    content: str
    base_sha256: str | None  # hash of the file when proposed; None = new file


class WriteProposal(BaseModel):
    approval: ApprovalRequest
    diff: str
    is_new_file: bool


class WriteResult(BaseModel):
    approval_id: str
    path: str
    created: bool  # True = new file, False = overwritten
    bytes_written: int
    sha256: str
    backup_path: str | None  # where the old version was saved


class WorkspaceWriter:
    def __init__(
        self,
        workspace_id: str,
        guard: WorkspaceGuard,
        audit: AuditLogger,
        approvals: ApprovalService,
        backup_root: Path,
    ) -> None:
        self.workspace_id = workspace_id
        self.guard = guard
        self.audit = audit
        self.approvals = approvals
        self.backup_root = backup_root.expanduser().resolve()
        if self.backup_root.is_relative_to(guard.root):
            raise WorkspaceError("backup directory must be outside the workspace")

    # --- public ----------------------------------------------------------

    def propose(self, path: str, content: str, summary: str, requested_by: str = "user") -> WriteProposal:
        """Ask for permission to write `content` to `path`. Writes nothing."""
        try:
            target = self.guard.resolve_for_write(path)
            data = content.encode("utf-8")
            if len(data) > self.guard.policy.max_file_bytes:
                raise FileTooLargeError(f"content exceeds {self.guard.policy.max_file_bytes} bytes: {path}")
            current = self._read_current(target, path)
            rel = self.guard.relative(target)
            action = ProposedAction(
                kind=FILE_WRITE_KIND,
                level=PermissionLevel.WRITE,
                workspace_id=self.workspace_id,
                target=rel,
                summary=summary,
                payload=FileWritePayload(content=content, base_sha256=_sha256(current)).model_dump(),
            )
            approval = self.approvals.request(action, requested_by)
        except (WorkspaceError, ApprovalError, ValueError) as exc:
            self._record("workspace.propose_write", path, exc)
            raise

        return WriteProposal(
            approval=approval,
            diff=make_diff(rel, _decode(current), content),
            is_new_file=current is None,
        )

    def diff(self, approval_id: str) -> str:
        """Diff between the file *as it is now* and the approved content."""
        req = self.approvals.get(approval_id)
        payload = self._payload(req)
        target = self.guard.resolve_for_write(req.action.target)
        current = self._read_current(target, req.action.target)
        return make_diff(req.action.target, _decode(current), payload.content)

    def apply(self, approval_id: str) -> WriteResult:
        """Perform an approved write. The approval is consumed (single use)."""
        target_label = approval_id
        try:
            req = self.approvals.get(approval_id)
            target_label = req.action.target
            payload = self._payload(req)
            target = self.guard.resolve_for_write(req.action.target)

            # 0. Is the approval usable at all? (approved, unexpired, unused)
            self.approvals.check(req.action, approval_id)

            # 1. Stale check BEFORE consuming: if the file changed since the
            #    proposal, the diff the user approved is no longer true.
            current = self._read_current(target, req.action.target)
            if _sha256(current) != payload.base_sha256:
                raise StaleFileError(
                    f"file changed after the write was proposed; propose again: {req.action.target}"
                )

            # 2. The gate: approved + unexpired + unused + identical action.
            self.approvals.authorize(req.action, approval_id)

            # 3. Backup, then atomic write.
            backup = self._backup(target, approval_id, req.action.target) if current is not None else None
            data = payload.content.encode("utf-8")
            _atomic_write(target, data)
        except (WorkspaceError, ApprovalError, OSError) as exc:
            self._record("workspace.write_file", target_label, exc)
            if isinstance(exc, OSError):
                raise WorkspaceError(f"write failed: {exc.__class__.__name__}") from None
            raise

        self.audit.record("workspace.write_file", req.action.target, "allowed", f"approval {approval_id}")
        logger.info("wrote %s (%d bytes) via approval %s", req.action.target, len(data), approval_id)
        return WriteResult(
            approval_id=approval_id,
            path=req.action.target,
            created=current is None,
            bytes_written=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            backup_path=str(backup) if backup else None,
        )

    # --- internals -------------------------------------------------------

    def _payload(self, req: ApprovalRequest) -> FileWritePayload:
        if req.action.kind != FILE_WRITE_KIND:
            raise UnsupportedActionError(f"not a file write: '{req.action.kind}'")
        if req.action.workspace_id != self.workspace_id:
            raise ActionMismatchError("approval belongs to a different workspace")
        try:
            return FileWritePayload.model_validate(req.action.payload)
        except ValidationError:
            raise UnsupportedActionError("malformed file.write payload") from None

    def _read_current(self, target: Path, label: str) -> bytes | None:
        """Current bytes of the target, or None if it does not exist yet."""
        if not target.exists():
            return None
        limit = self.guard.policy.max_file_bytes
        with target.open("rb") as fh:
            data = fh.read(limit + 1)
        if len(data) > limit:
            raise FileTooLargeError(f"existing file exceeds {limit} bytes: {label}")
        if b"\x00" in data[:8192] or _decode(data) is None:
            raise NotTextFileError(f"refusing to overwrite a binary / non-UTF-8 file: {label}")
        return data

    def _backup(self, target: Path, approval_id: str, rel: str) -> Path:
        backup = self.backup_root / approval_id / rel
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup)
        return backup

    def _record(self, action: str, target: str, exc: Exception) -> None:
        outcome = "denied" if isinstance(exc, (AccessDeniedError, ApprovalError, StaleFileError)) else "error"
        self.audit.record(action, target, outcome, str(exc))


# --- helpers -------------------------------------------------------------


def make_diff(rel_path: str, old: str | None, new: str) -> str:
    """Unified diff (like `git diff`). Empty string = no change."""
    old_lines = (old or "").splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    fromfile = f"a/{rel_path}" if old is not None else "/dev/null"
    return "".join(difflib.unified_diff(old_lines, new_lines, fromfile=fromfile, tofile=f"b/{rel_path}"))


def _sha256(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _decode(data: bytes | None) -> str | None:
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _atomic_write(target: Path, data: bytes) -> None:
    """Write to a temp file in the same folder, then rename over the target.

    os.replace() is atomic: readers see either the old file or the new one,
    never a half-written file — even if the process crashes mid-write.
    """
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".squafix-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)  # keep original permissions
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

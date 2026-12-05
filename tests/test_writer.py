"""Tests for approved file writes (guard.resolve_for_write + WorkspaceWriter)."""

import os
from datetime import timedelta
from pathlib import Path

import pytest

from squafix.core.audit import AuditLogger
from squafix.permissions import (
    ApprovalService,
    ApprovalStateError,
    ApprovalStatus,
    ApprovalStore,
    PermissionLevel,
    ProposedAction,
    UnsupportedActionError,
)
from squafix.workspace import (
    AccessDeniedError,
    AccessPolicy,
    FileTooLargeError,
    NotTextFileError,
    PathNotFoundError,
    StaleFileError,
    WorkspaceError,
    WorkspaceGuard,
)
from squafix.workspace.writer import WorkspaceWriter, make_diff


@pytest.fixture
def guard(sample_repo: Path) -> WorkspaceGuard:
    return WorkspaceGuard(sample_repo, AccessPolicy(max_file_bytes=1_000))


@pytest.fixture
def approvals(tmp_path: Path, audit: AuditLogger) -> ApprovalService:
    return ApprovalService(ApprovalStore(tmp_path / "data" / "a.db"), audit, ttl=timedelta(minutes=30))


@pytest.fixture
def writer(guard: WorkspaceGuard, audit: AuditLogger, approvals: ApprovalService, tmp_path: Path) -> WorkspaceWriter:
    return WorkspaceWriter("repo", guard, audit, approvals, backup_root=tmp_path / "backups")


def approved(writer: WorkspaceWriter, path: str, content: str) -> str:
    proposal = writer.propose(path, content, summary="test change")
    writer.approvals.approve(proposal.approval.id)
    return proposal.approval.id


def leftover_temp_files(folder: Path) -> list[Path]:
    return list(folder.rglob(".squafix-*.tmp"))


# ---------- guard.resolve_for_write ----------


@pytest.mark.parametrize("ok_path", ["src/app.py", "src/new_file.py", "NEW.md"])
def test_write_path_allowed(guard: WorkspaceGuard, sample_repo: Path, ok_path: str):
    assert guard.resolve_for_write(ok_path) == sample_repo / ok_path


@pytest.mark.parametrize(
    "bad_path",
    [".env", ".env.local", "config/server.pem", ".git/config", ".git/hooks/pre-commit",
     "node_modules/x.js", "../escape.txt", "/tmp/evil.txt", "src/..", ".", "a\x00b"],
)
def test_write_path_denied(guard: WorkspaceGuard, bad_path: str):
    with pytest.raises(AccessDeniedError):
        guard.resolve_for_write(bad_path)


def test_write_refuses_symlink_target(guard: WorkspaceGuard, sample_repo: Path):
    (sample_repo / "link.txt").symlink_to(sample_repo / "README.md")
    with pytest.raises(AccessDeniedError, match="symlink"):
        guard.resolve_for_write("link.txt")


def test_write_refuses_symlinked_parent_escaping(guard: WorkspaceGuard, sample_repo: Path, outside_file: Path):
    (sample_repo / "out").symlink_to(outside_file.parent)
    with pytest.raises(AccessDeniedError, match="outside"):
        guard.resolve_for_write("out/new.txt")


def test_write_needs_existing_parent(guard: WorkspaceGuard):
    with pytest.raises(PathNotFoundError):
        guard.resolve_for_write("no_such_dir/file.py")


def test_write_refuses_directory_target(guard: WorkspaceGuard):
    with pytest.raises(WorkspaceError, match="not a regular file"):
        guard.resolve_for_write("src")


# ---------- propose ----------


def test_propose_writes_nothing_and_returns_diff(writer: WorkspaceWriter, sample_repo: Path):
    before = (sample_repo / "src" / "app.py").read_text()
    proposal = writer.propose("src/app.py", "print('hello')\nprint('SQUAFIX')\n", "greet")

    assert proposal.approval.status is ApprovalStatus.PENDING
    assert proposal.is_new_file is False
    assert "-print('world')" in proposal.diff
    assert "+print('SQUAFIX')" in proposal.diff
    assert (sample_repo / "src" / "app.py").read_text() == before


def test_propose_new_file_diff(writer: WorkspaceWriter):
    proposal = writer.propose("NOTES.md", "# Notes\n", "add notes")
    assert proposal.is_new_file is True
    assert proposal.diff.startswith("--- /dev/null")


def test_propose_secret_is_denied_and_audited(writer: WorkspaceWriter, audit: AuditLogger):
    with pytest.raises(AccessDeniedError):
        writer.propose(".env", "API_KEY=stolen\n", "x")
    event = audit.read_events()[-1]
    assert (event.action, event.outcome) == ("workspace.propose_write", "denied")


def test_propose_too_large(writer: WorkspaceWriter):
    with pytest.raises(FileTooLargeError):
        writer.propose("big.txt", "x" * 1_001, "too big")


def test_propose_over_binary_file_refused(writer: WorkspaceWriter):
    with pytest.raises(NotTextFileError):
        writer.propose("logo.png", "not an image\n", "overwrite image")


# ---------- apply: happy paths ----------


def test_apply_overwrites_with_backup(writer: WorkspaceWriter, sample_repo: Path):
    original = (sample_repo / "src" / "app.py").read_text()
    approval_id = approved(writer, "src/app.py", "print('v2')\n")

    result = writer.apply(approval_id)

    assert (sample_repo / "src" / "app.py").read_text() == "print('v2')\n"
    assert result.created is False
    assert result.backup_path is not None
    assert Path(result.backup_path).read_text() == original
    assert not Path(result.backup_path).is_relative_to(sample_repo)
    assert writer.approvals.get(approval_id).status is ApprovalStatus.CONSUMED


def test_apply_creates_new_file_without_backup(writer: WorkspaceWriter, sample_repo: Path):
    result = writer.apply(approved(writer, "src/new.py", "x = 1\n"))
    assert (sample_repo / "src" / "new.py").read_text() == "x = 1\n"
    assert result.created is True
    assert result.backup_path is None


def test_apply_preserves_file_permissions(writer: WorkspaceWriter, sample_repo: Path):
    script = sample_repo / "run.sh"
    script.write_text("echo old\n")
    script.chmod(0o755)
    writer.apply(approved(writer, "run.sh", "echo new\n"))
    assert script.stat().st_mode & 0o777 == 0o755


def test_apply_leaves_no_temp_files(writer: WorkspaceWriter, sample_repo: Path):
    writer.apply(approved(writer, "src/app.py", "y = 2\n"))
    assert leftover_temp_files(sample_repo) == []


# ---------- apply: refusals ----------


def test_apply_pending_is_refused(writer: WorkspaceWriter, sample_repo: Path):
    before = (sample_repo / "src" / "app.py").read_text()
    proposal = writer.propose("src/app.py", "HACKED\n", "x")
    with pytest.raises(ApprovalStateError, match="pending"):
        writer.apply(proposal.approval.id)
    assert (sample_repo / "src" / "app.py").read_text() == before


def test_apply_rejected_is_refused(writer: WorkspaceWriter, sample_repo: Path):
    proposal = writer.propose("src/app.py", "HACKED\n", "x")
    writer.approvals.reject(proposal.approval.id)
    with pytest.raises(ApprovalStateError, match="rejected"):
        writer.apply(proposal.approval.id)
    assert "HACKED" not in (sample_repo / "src" / "app.py").read_text()


def test_apply_twice_is_refused(writer: WorkspaceWriter):
    approval_id = approved(writer, "src/app.py", "v2\n")
    writer.apply(approval_id)
    with pytest.raises(ApprovalStateError, match="consumed"):
        writer.apply(approval_id)


def test_stale_file_is_refused_and_approval_kept(writer: WorkspaceWriter, sample_repo: Path):
    approval_id = approved(writer, "src/app.py", "agent version\n")
    (sample_repo / "src" / "app.py").write_text("human edited meanwhile\n")

    with pytest.raises(StaleFileError):
        writer.apply(approval_id)

    assert (sample_repo / "src" / "app.py").read_text() == "human edited meanwhile\n"
    assert writer.approvals.get(approval_id).status is ApprovalStatus.APPROVED


def test_new_file_created_by_someone_else_is_stale(writer: WorkspaceWriter, sample_repo: Path):
    approval_id = approved(writer, "src/new.py", "agent\n")
    (sample_repo / "src" / "new.py").write_text("someone else\n")
    with pytest.raises(StaleFileError):
        writer.apply(approval_id)


def test_target_turned_into_secret_symlink_is_refused(writer: WorkspaceWriter, sample_repo: Path):
    approval_id = approved(writer, "src/new.py", "x\n")
    (sample_repo / "src" / "new.py").symlink_to(sample_repo / ".env")
    with pytest.raises(AccessDeniedError):
        writer.apply(approval_id)
    assert "super-secret-value" in (sample_repo / ".env").read_text()


def test_non_file_write_approval_is_unsupported(writer: WorkspaceWriter):
    req = writer.approvals.request(
        ProposedAction(kind="command.run", level=PermissionLevel.EXECUTE, workspace_id="repo",
                       target="pytest", summary="run tests"),
        "agent",
    )
    writer.approvals.approve(req.id)
    with pytest.raises(UnsupportedActionError):
        writer.apply(req.id)


def test_malformed_payload_is_unsupported(writer: WorkspaceWriter):
    req = writer.approvals.request(
        ProposedAction(kind="file.write", level=PermissionLevel.WRITE, workspace_id="repo",
                       target="src/app.py", summary="bad", payload={"content": 123}),
        "agent",
    )
    writer.approvals.approve(req.id)
    with pytest.raises(UnsupportedActionError):
        writer.apply(req.id)


def test_backup_dir_inside_workspace_is_rejected(guard, audit, approvals, sample_repo: Path):
    with pytest.raises(WorkspaceError, match="outside the workspace"):
        WorkspaceWriter("repo", guard, audit, approvals, backup_root=sample_repo / "backups")


# ---------- audit & diff ----------


def test_write_is_audited_without_content(writer: WorkspaceWriter, audit: AuditLogger):
    writer.apply(approved(writer, "src/app.py", "UNIQUE-CONTENT-123\n"))
    events = [(e.action, e.outcome) for e in audit.read_events()]
    assert ("workspace.write_file", "allowed") in events
    assert "UNIQUE-CONTENT-123" not in audit.log_path.read_text()


def test_diff_reflects_current_file(writer: WorkspaceWriter):
    approval_id = approved(writer, "src/app.py", "print('hello')\n")
    assert "-print('world')" in writer.diff(approval_id)


def test_make_diff_no_change_is_empty():
    assert make_diff("a.py", "same\n", "same\n") == ""


def test_os_error_does_not_leave_temp_file(writer: WorkspaceWriter, sample_repo: Path, monkeypatch):
    approval_id = approved(writer, "src/app.py", "v2\n")

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(WorkspaceError, match="write failed"):
        writer.apply(approval_id)
    assert leftover_temp_files(sample_repo) == []
    assert "print('hello')" in (sample_repo / "src" / "app.py").read_text()

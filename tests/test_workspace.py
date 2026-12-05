"""Security tests for the read-only workspace layer.

Each test is one attack or edge case the guard must handle.
"""

from pathlib import Path

import pytest

from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.workspace import (
    AccessDeniedError,
    FileTooLargeError,
    NotTextFileError,
    WorkspaceError,
    WorkspaceNotApprovedError,
    WorkspaceReader,
    open_workspace,
)

# ---------- happy path ----------


def test_reads_normal_file(reader: WorkspaceReader):
    result = reader.read_text("src/app.py")
    assert result.path == "src/app.py"
    assert result.line_count == 2
    assert "hello" in result.content


def test_reads_absolute_path_inside_workspace(reader: WorkspaceReader, sample_repo: Path):
    result = reader.read_text(sample_repo / "README.md")
    assert result.path == "README.md"


def test_env_example_template_is_allowed(reader: WorkspaceReader):
    assert reader.read_text(".env.example").content == "API_KEY=\n"


# ---------- path traversal / escape ----------


@pytest.mark.parametrize("bad_path", ["../outside/passwords.txt", "src/../../outside/passwords.txt"])
def test_blocks_dot_dot_traversal(reader: WorkspaceReader, outside_file: Path, bad_path: str):
    with pytest.raises(AccessDeniedError, match="outside the workspace"):
        reader.read_text(bad_path)


def test_blocks_absolute_path_outside(reader: WorkspaceReader, outside_file: Path):
    with pytest.raises(AccessDeniedError):
        reader.read_text(outside_file)


def test_blocks_symlink_pointing_outside(reader: WorkspaceReader, sample_repo: Path, outside_file: Path):
    (sample_repo / "innocent.txt").symlink_to(outside_file)
    with pytest.raises(AccessDeniedError, match="outside the workspace"):
        reader.read_text("innocent.txt")


def test_blocks_symlink_pointing_to_secret(reader: WorkspaceReader, sample_repo: Path):
    (sample_repo / "notes.txt").symlink_to(sample_repo / ".env")
    with pytest.raises(AccessDeniedError, match="secret"):
        reader.read_text("notes.txt")


def test_blocks_null_byte(reader: WorkspaceReader):
    with pytest.raises(AccessDeniedError, match="null byte"):
        reader.read_text("src/app.py\x00.txt")


# ---------- secrets and ignored folders ----------


@pytest.mark.parametrize("secret", [".env", "config/server.pem", "./.env", "src/../.env"])
def test_blocks_secret_files(reader: WorkspaceReader, secret: str):
    with pytest.raises(AccessDeniedError, match="secret"):
        reader.read_text(secret)


@pytest.mark.parametrize("ignored", [".git/config", "node_modules/lib/index.js", ".GIT/config"])
def test_blocks_ignored_directories(reader: WorkspaceReader, ignored: str):
    with pytest.raises(AccessDeniedError, match="ignored directory"):
        reader.read_text(ignored)


# ---------- file type / size ----------


def test_rejects_binary_file(reader: WorkspaceReader):
    with pytest.raises(NotTextFileError):
        reader.read_text("logo.png")


def test_rejects_file_over_size_limit(reader: WorkspaceReader, sample_repo: Path):
    (sample_repo / "big.txt").write_text("x" * 1_001)
    with pytest.raises(FileTooLargeError):
        reader.read_text("big.txt")


def test_missing_file_is_error_not_crash(reader: WorkspaceReader):
    with pytest.raises(WorkspaceError, match="not found"):
        reader.read_text("nope.py")


def test_directory_is_not_readable_as_file(reader: WorkspaceReader):
    with pytest.raises(WorkspaceError, match="not a regular file"):
        reader.read_text("src")


# ---------- directory listing ----------


def test_list_dir_hides_secrets_and_ignored(reader: WorkspaceReader, sample_repo: Path, outside_file: Path):
    (sample_repo / "escape").symlink_to(outside_file)
    names = [e.name for e in reader.list_dir(".")]

    assert names == ["config", "src", ".env.example", "logo.png", "README.md"]
    for hidden in [".env", ".git", "node_modules", "escape"]:
        assert hidden not in names


def test_list_dir_cannot_list_outside(reader: WorkspaceReader):
    with pytest.raises(AccessDeniedError):
        reader.list_dir("..")


# ---------- audit log ----------


def test_audit_records_allowed_and_denied(reader: WorkspaceReader, audit: AuditLogger):
    reader.read_text("README.md")
    with pytest.raises(AccessDeniedError):
        reader.read_text(".env")

    events = audit.read_events()
    assert [(e.action, e.target, e.outcome) for e in events] == [
        ("workspace.read_file", "README.md", "allowed"),
        ("workspace.read_file", ".env", "denied"),
    ]


def test_audit_never_contains_file_contents(reader: WorkspaceReader, audit: AuditLogger):
    reader.read_text("src/app.py")
    with pytest.raises(AccessDeniedError):
        reader.read_text(".env")

    raw_log = audit.log_path.read_text()
    assert "hello" not in raw_log
    assert "super-secret-value" not in raw_log


# ---------- approved roots ----------


def test_open_workspace_requires_approval(sample_repo: Path, tmp_path: Path):
    settings = Settings(_env_file=None, workspace_roots=[], audit_log_path=tmp_path / "a.jsonl")
    with pytest.raises(WorkspaceNotApprovedError):
        open_workspace(sample_repo, settings)


def test_open_workspace_subfolder_of_approved_root_is_not_approved(sample_repo: Path, tmp_path: Path):
    settings = Settings(_env_file=None, workspace_roots=[sample_repo], audit_log_path=tmp_path / "a.jsonl")
    with pytest.raises(WorkspaceNotApprovedError):
        open_workspace(sample_repo / "src", settings)


def test_open_workspace_approved_root_works(sample_repo: Path, tmp_path: Path):
    settings = Settings(_env_file=None, workspace_roots=[sample_repo], audit_log_path=tmp_path / "a.jsonl")
    reader = open_workspace(sample_repo, settings)
    assert reader.read_text("README.md").content == "# Demo\n"


def test_workspace_roots_parsed_from_env(monkeypatch: pytest.MonkeyPatch, sample_repo: Path):
    monkeypatch.setenv("SQUAFIX_WORKSPACE_ROOTS", f'["{sample_repo}"]')
    assert Settings(_env_file=None).workspace_roots == [sample_repo]

from pathlib import Path

import pytest

from squafix.core.audit import AuditLogger
from squafix.workspace import AccessPolicy, WorkspaceGuard, WorkspaceReader


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test inside its own temp dir, so default relative paths
    (logs/audit.jsonl, data/squafix.db) never touch the real project."""
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    """A small fake repository with normal, ignored and secret files."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("print('hello')\nprint('world')\n")
    (repo / "README.md").write_text("# Demo\n")
    (repo / ".env").write_text("API_KEY=super-secret-value\n")
    (repo / ".env.example").write_text("API_KEY=\n")
    (repo / "config").mkdir()
    (repo / "config" / "server.pem").write_text("-----BEGIN PRIVATE KEY-----\n")
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("[core]\n")
    (repo / "node_modules" / "lib").mkdir(parents=True)
    (repo / "node_modules" / "lib" / "index.js").write_text("module.exports = 1\n")
    (repo / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    return repo


@pytest.fixture
def outside_file(tmp_path: Path) -> Path:
    """A file that lives OUTSIDE the workspace root."""
    target = tmp_path / "outside" / "passwords.txt"
    target.parent.mkdir()
    target.write_text("root:hunter2\n")
    return target


@pytest.fixture
def audit(tmp_path: Path) -> AuditLogger:
    return AuditLogger(tmp_path / "logs" / "audit.jsonl")


@pytest.fixture
def reader(sample_repo: Path, audit: AuditLogger) -> WorkspaceReader:
    guard = WorkspaceGuard(sample_repo, AccessPolicy(max_file_bytes=1_000))
    return WorkspaceReader(guard, audit)

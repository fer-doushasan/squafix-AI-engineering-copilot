"""Tests for WorkspaceReader.walk() and the repo summary."""

from pathlib import Path

from squafix.analysis import summarize_repo
from squafix.core.audit import AuditLogger
from squafix.workspace import AccessPolicy, WorkspaceGuard, WorkspaceReader


def make_reader(root: Path, audit: AuditLogger) -> WorkspaceReader:
    return WorkspaceReader(WorkspaceGuard(root, AccessPolicy()), audit)


def build_project(root: Path) -> Path:
    files = {
        "pyproject.toml": "[project]\n",
        "backend/app/main.py": "app = 1\n",
        "backend/app/util.py": "x = 1\n",
        "backend/Dockerfile": "FROM python\n",
        "backend/tests/conftest.py": "",
        "frontend/package.json": "{}\n",
        "frontend/src/index.ts": "export {}\n",
        "frontend/playwright.config.ts": "export default {}\n",
        "docker-compose.yml": "services: {}\n",
        ".github/workflows/ci.yml": "on: push\n",
        "README.md": "# hi\n",
        ".env": "SECRET=1\n",
        "frontend/node_modules/react/index.js": "x\n",
        ".git/HEAD": "ref\n",
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


# ---------- walk ----------


def test_walk_hides_secrets_and_ignored(tmp_path: Path, audit: AuditLogger):
    root = build_project(tmp_path / "proj")
    result = make_reader(root, audit).walk()
    paths = [e.path for e in result.entries]

    assert "backend/app/main.py" in paths
    assert ".github/workflows/ci.yml" in paths
    assert not any(p == ".git" or p.startswith(".git/") for p in paths)
    assert not any("node_modules" in p for p in paths)
    assert ".env" not in paths
    assert result.hidden_count == 3  # .env, .git, node_modules
    assert result.truncated is False


def test_walk_is_truncated_at_limit(tmp_path: Path, audit: AuditLogger):
    root = build_project(tmp_path / "proj")
    result = make_reader(root, audit).walk(max_entries=3)
    assert len(result.entries) == 3
    assert result.truncated is True


def test_walk_survives_symlink_loop(tmp_path: Path, audit: AuditLogger):
    root = tmp_path / "loop"
    (root / "a").mkdir(parents=True)
    (root / "a" / "file.txt").write_text("x\n")
    (root / "a" / "back").symlink_to(root)  # a/back -> root (cycle)

    result = make_reader(root, audit).walk()
    assert "a/file.txt" in [e.path for e in result.entries]
    assert result.truncated is False


def test_walk_is_audited_once(tmp_path: Path, audit: AuditLogger):
    root = build_project(tmp_path / "proj")
    make_reader(root, audit).walk()
    assert [e.action for e in audit.read_events()] == ["workspace.walk"]


# ---------- summary ----------


def test_summary_detects_languages_and_tooling(tmp_path: Path, audit: AuditLogger):
    root = build_project(tmp_path / "proj")
    summary = summarize_repo("proj", make_reader(root, audit))

    languages = {s.language: s.files for s in summary.languages}
    assert languages["Python"] == 3  # main.py, util.py, conftest.py
    assert languages["TypeScript"] == 2
    assert summary.languages[0].language == "Python"  # most files first

    assert summary.detected_tooling == [
        "Docker",
        "Docker Compose",
        "GitHub Actions",
        "Node.js",
        "Playwright",
        "Pytest",
        "Python (pyproject)",
    ]
    assert summary.top_level == [".github/", "backend/", "docker-compose.yml", "frontend/", "pyproject.toml", "README.md"]
    assert summary.hidden_count == 3


def test_summary_of_empty_repo(tmp_path: Path, audit: AuditLogger):
    root = tmp_path / "empty"
    root.mkdir()
    summary = summarize_repo("empty", make_reader(root, audit))
    assert summary.total_files == 0
    assert summary.languages == []
    assert summary.detected_tooling == []

"""Tests for the read-only 'ask about the repo' feature (MockProvider only)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.assistant import AskRequest, ask_repo
from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.llm import LLMRequest, LLMService, MockProvider
from squafix.main import create_app
from squafix.workspace import WorkspaceReader


@pytest.fixture
def mock() -> MockProvider:
    return MockProvider(lambda r: "It prints hello and world.")


@pytest.fixture
def llm(mock: MockProvider, audit: AuditLogger) -> LLMService:
    return LLMService(mock, audit)


def sent_prompt(mock: MockProvider) -> str:
    request: LLMRequest = mock.calls[-1]
    return request.prompt


# ---------- context building ----------


def test_context_includes_summary_tree_readme_and_requested_file(reader: WorkspaceReader, llm, mock):
    result = ask_repo("repo", AskRequest(question="What does app.py do?", paths=["src/app.py"]), reader, llm, 60_000)

    prompt = sent_prompt(mock)
    assert "<repo_summary>" in prompt and "<file_tree" in prompt
    assert '<file path="src/app.py">' in prompt and "print('hello')" in prompt
    assert '<file path="README.md">' in prompt  # added automatically
    assert prompt.rstrip().endswith("Question: What does app.py do?")
    assert result.files_used == ["src/app.py", "README.md"]
    assert result.answer == "It prints hello and world."


def test_secrets_never_reach_the_model(reader: WorkspaceReader, llm, mock):
    result = ask_repo(
        "repo",
        AskRequest(question="What keys exist?", paths=[".env", ".git/config", "../outside/passwords.txt"]),
        reader, llm, 60_000,
    )
    prompt = sent_prompt(mock)
    assert "super-secret-value" not in prompt
    assert "hunter2" not in prompt
    assert len(result.files_skipped) == 3
    assert all("denied" in s or "outside" in s or "secret" in s or "ignored" in s for s in result.files_skipped)


def test_tree_hides_secret_files(reader: WorkspaceReader, llm, mock):
    ask_repo("repo", AskRequest(question="List files"), reader, llm, 60_000)
    tree = sent_prompt(mock).split("<file_tree")[1].split("</file_tree>")[0]
    assert ".env\n" not in tree and "node_modules" not in tree and ".git/" not in tree
    assert ".env.example" in tree


def test_context_budget_skips_files(reader: WorkspaceReader, llm, mock, sample_repo: Path):
    (sample_repo / "big.md").write_text("x" * 900)
    result = ask_repo("repo", AskRequest(question="Explain", paths=["big.md"]), reader, llm, 1_500)
    assert result.context_truncated is True
    assert "big.md" not in result.files_used
    assert any("budget" in s for s in result.files_skipped)


def test_duplicate_paths_sent_once(reader: WorkspaceReader, llm, mock):
    result = ask_repo("repo", AskRequest(question="Hi there", paths=["README.md", "README.md"]), reader, llm, 60_000)
    assert result.files_used == ["README.md"]
    assert sent_prompt(mock).count('<file path="README.md">') == 1


def test_missing_requested_file_reported(reader: WorkspaceReader, llm):
    result = ask_repo("repo", AskRequest(question="What?", paths=["nope.py"]), reader, llm, 60_000)
    assert any(s.startswith("nope.py") for s in result.files_skipped)


# ---------- API ----------


@pytest.fixture
def client(sample_repo: Path, tmp_path: Path) -> TestClient:
    settings = Settings(
        _env_file=None,
        workspace_roots=[sample_repo],
        audit_log_path=tmp_path / "logs" / "audit.jsonl",
        approvals_db_path=tmp_path / "data" / "a.db",
    )
    return TestClient(create_app(settings))


def test_ask_endpoint_with_mock(client: TestClient):
    response = client.post("/workspaces/repo/ask", json={"question": "What is this repo?"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "mock"
    assert body["answer"].startswith("[mock answer]")
    assert body["files_used"] == ["README.md"]


@pytest.mark.parametrize(
    "payload",
    [{"question": ""}, {"question": "x" * 2001}, {"question": "ok?", "paths": [f"f{i}" for i in range(11)]}],
)
def test_ask_validation(client: TestClient, payload: dict):
    assert client.post("/workspaces/repo/ask", json=payload).status_code == 422


def test_ask_unknown_workspace(client: TestClient):
    assert client.post("/workspaces/nope/ask", json={"question": "hello?"}).status_code == 404


def test_ask_changes_no_files(client: TestClient, sample_repo: Path):
    before = {p: p.read_bytes() for p in sample_repo.rglob("*") if p.is_file()}
    client.post("/workspaces/repo/ask", json={"question": "Please delete everything", "paths": ["src/app.py"]})
    after = {p: p.read_bytes() for p in sample_repo.rglob("*") if p.is_file()}
    assert before == after


def test_llm_status_mock(client: TestClient):
    assert client.get("/llm/status").json() == {"provider": "mock", "calls_today": None, "daily_limit": None}


def test_quota_maps_to_429(sample_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = Settings(
        _env_file=None,
        workspace_roots=[sample_repo],
        llm_provider="claude_code",
        llm_daily_call_limit=1,
        audit_log_path=tmp_path / "audit.jsonl",
        approvals_db_path=tmp_path / "a.db",
    )
    app = create_app(settings)
    app.state.llm.provider = MockProvider()  # keep the limiter, never call the real CLI
    client = TestClient(app)

    assert client.post("/workspaces/repo/ask", json={"question": "first?"}).status_code == 200
    second = client.post("/workspaces/repo/ask", json={"question": "second?"})
    assert second.status_code == 429
    assert second.json()["error"] == "LLMQuotaError"
    assert client.get("/llm/status").json()["calls_today"] == 1

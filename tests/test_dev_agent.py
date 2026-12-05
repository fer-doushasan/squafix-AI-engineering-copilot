"""Dev Agent tests with a scripted MockProvider (no real model)."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.agents import DevAgent, DevReviewRequest, Finding
from squafix.agents.common import extract_json_object, keep_grounded, numbered
from squafix.core.config import Settings
from squafix.llm import LLMResponseError, LLMService, LLMUnavailableError, MockProvider
from squafix.main import create_app
from squafix.workspace import AccessDeniedError, PathNotFoundError, WorkspaceError


def review_json(**overrides) -> str:
    data = {
        "summary": "Small module; one real bug.",
        "findings": [
            {"file": "src/app.py", "line": 1, "severity": "minor", "category": "maintainability",
             "title": "no docstring", "explanation": "", "suggestion": "add one"},
            {"file": "src/app.py", "line": 2, "severity": "major", "category": "bug",
             "title": "wrong value", "explanation": "x", "suggestion": "fix"},
            {"file": "src/ghost.py", "line": 3, "severity": "critical", "category": "security",
             "title": "hallucinated", "explanation": "", "suggestion": ""},
            {"file": "src/app.py", "line": 9999, "severity": "info", "category": "style",
             "title": "bad line", "explanation": "", "suggestion": ""},
        ],
    }
    data.update(overrides)
    return json.dumps(data)


def make_agent(reader, audit, answer: str, max_chars: int = 60_000):
    provider = MockProvider(lambda r: answer)
    return DevAgent("repo", reader, LLMService(provider, audit), audit, max_chars), provider


# ---------- helpers ----------


def test_extract_json_handles_fences_and_prose():
    assert extract_json_object('```json\n{"a": 1}\n```', "x") == {"a": 1}
    assert extract_json_object('Sure! {"a": 2} done', "x") == {"a": 2}
    with pytest.raises(LLMResponseError):
        extract_json_object("no json here", "x")
    with pytest.raises(LLMResponseError):
        extract_json_object("{not json}", "x")


def test_numbered():
    assert numbered("a\nb") == "    1| a\n    2| b"


def test_keep_grounded():
    f = lambda file, line: Finding(file=file, line=line, severity="info", category="bug", title="t")  # noqa: E731
    kept, dropped = keep_grounded([f("a.py", 2), f("b.py", 1), f("a.py", 50)], {"a.py": 10})
    assert dropped == 1 and [k.line for k in kept] == [2, None]


# ---------- agent ----------


def test_review_sorts_and_drops_hallucinations(reader, audit):
    agent, provider = make_agent(reader, audit, review_json())
    result = agent.review(DevReviewRequest(paths=["src/app.py"], focus="bugs"))

    assert result.files_reviewed == ["src/app.py"]
    assert result.dropped_findings == 1
    assert [f.severity for f in result.findings] == ["major", "minor", "info"]
    assert result.findings[-1].line is None  # impossible line cleared
    prompt = provider.calls[-1].prompt
    assert '<file path="src/app.py">' in prompt and "    1| " in prompt and "Focus especially on: bugs" in prompt


def test_review_refuses_secrets_before_llm(reader, audit):
    agent, provider = make_agent(reader, audit, review_json())
    with pytest.raises(AccessDeniedError):
        agent.review(DevReviewRequest(paths=[".env"]))
    with pytest.raises(PathNotFoundError):
        agent.review(DevReviewRequest(paths=["nope.py"]))
    assert provider.calls == []


def test_review_budget_exceeded(reader, audit):
    agent, provider = make_agent(reader, audit, review_json(), max_chars=10)
    with pytest.raises(WorkspaceError):
        agent.review(DevReviewRequest(paths=["src/app.py"]))
    assert provider.calls == []


@pytest.mark.parametrize("answer", ["not json", json.dumps({"findings": [{"file": "x"}]})])
def test_review_bad_model_output(reader, audit, answer):
    agent, _ = make_agent(reader, audit, answer)
    with pytest.raises(LLMResponseError):
        agent.review(DevReviewRequest(paths=["src/app.py"]))


def test_review_needs_real_model(reader, audit):
    agent = DevAgent("repo", reader, LLMService(MockProvider(), audit), audit, 60_000)
    with pytest.raises(LLMUnavailableError):
        agent.review(DevReviewRequest(paths=["src/app.py"]))


# ---------- API ----------


@pytest.fixture
def client(sample_repo: Path, tmp_path: Path):
    settings = Settings(_env_file=None, workspace_roots=[sample_repo],
                        audit_log_path=tmp_path / "logs" / "a.jsonl", approvals_db_path=tmp_path / "data" / "a.db")
    app = create_app(settings)
    app.state.llm.provider = MockProvider(lambda r: review_json())
    return TestClient(app), sample_repo.name


def test_api_review(client):
    c, ws = client
    r = c.post(f"/workspaces/{ws}/agents/dev/review", json={"paths": ["src/app.py"]})
    assert r.status_code == 200, r.text
    assert len(r.json()["findings"]) == 3
    assert c.post(f"/workspaces/{ws}/agents/dev/review", json={"paths": [".env"]}).status_code == 403
    assert c.post(f"/workspaces/{ws}/agents/dev/review", json={"paths": []}).status_code == 422
    assert c.post("/workspaces/nope/agents/dev/review", json={"paths": ["a.py"]}).status_code == 404

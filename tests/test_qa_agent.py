"""QA Agent tests with a scripted MockProvider (no real model)."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.agents import QAAgent, QARequest
from squafix.agents.qa import import_hint, parse_model_plan
from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.llm import LLMResponseError, LLMService, LLMUnavailableError, MockProvider
from squafix.main import create_app
from squafix.permissions import ApprovalService, ApprovalStatus, ApprovalStore
from squafix.workspace import AccessDeniedError, PathNotFoundError, WorkspaceError, WorkspaceReader
from squafix.workspace.writer import WorkspaceWriter

GOOD_CODE = """from app import greet


def test_greet_returns_hello():
    assert greet() == "hello"


def test_greet_is_string():
    assert isinstance(greet(), str)
"""


def plan_json(code: str = GOOD_CODE, **overrides) -> str:
    plan = {
        "scenarios": [
            {"id": "TC-01", "title": "greet returns hello", "type": "positive", "priority": "high",
             "expected": "'hello'"},
            {"id": "TC-02", "title": "greet type", "type": "edge", "priority": "low", "expected": "str"},
        ],
        "test_code": code,
        "notes": "assumes greet() takes no args",
    }
    plan.update(overrides)
    return json.dumps(plan)


@pytest.fixture
def repo_with_tests(sample_repo: Path) -> Path:
    (sample_repo / "tests").mkdir()
    (sample_repo / "tests" / "conftest.py").write_text("import pytest\n")
    return sample_repo


def make_agent(reader: WorkspaceReader, audit: AuditLogger, tmp_path: Path, answer: str):
    provider = MockProvider(lambda r: answer)
    approvals = ApprovalService(ApprovalStore(tmp_path / "data" / "a.db"), audit, ttl=timedelta(minutes=30))
    writer = WorkspaceWriter("repo", reader.guard, audit, approvals, backup_root=tmp_path / "backups")
    agent = QAAgent("repo", reader, writer, LLMService(provider, audit), audit, max_context_chars=60_000)
    return agent, provider, approvals


# ---------- happy path ----------


def test_plan_and_pending_proposal(reader, audit, tmp_path, repo_with_tests: Path):
    agent, provider, approvals = make_agent(reader, audit, tmp_path, plan_json())
    result = agent.create_test_plan(QARequest(requirement="greet says hello", target_paths=["src/app.py"]))

    assert [s.id for s in result.scenarios] == ["TC-01", "TC-02"]
    assert result.test_path == "tests/test_app.py"
    assert result.code_check.test_count == 2 and result.code_check.warnings == []
    assert result.approval.status is ApprovalStatus.PENDING
    assert result.approval.requested_by == "qa-agent"
    assert "+def test_greet_returns_hello" in result.diff
    # Proposed, NOT written:
    assert not (repo_with_tests / "tests" / "test_app.py").exists()


def test_prompt_contains_source_requirement_and_import_hint(reader, audit, tmp_path, repo_with_tests):
    agent, provider, _ = make_agent(reader, audit, tmp_path, plan_json())
    agent.create_test_plan(QARequest(requirement="REQ-TEXT-42", target_paths=["src/app.py"]))
    prompt = provider.calls[-1].prompt
    assert "REQ-TEXT-42" in prompt
    assert "print('hello')" in prompt
    assert 'import_hint="app"' in prompt
    assert "conftest.py" in prompt


def test_approved_proposal_can_be_applied(reader, audit, tmp_path, repo_with_tests):
    agent, _, approvals = make_agent(reader, audit, tmp_path, plan_json())
    result = agent.create_test_plan(QARequest(target_paths=["src/app.py"]))
    approvals.approve(result.approval.id)
    agent.writer.apply(result.approval.id)
    assert (repo_with_tests / "tests" / "test_app.py").read_text() == GOOD_CODE


def test_scenarios_only_mode(reader, audit, tmp_path):
    agent, _, _ = make_agent(reader, audit, tmp_path, plan_json(code=""))
    result = agent.create_test_plan(QARequest(requirement="login locks after 3 failures", propose_file=False))
    assert len(result.scenarios) == 2
    assert result.approval is None and result.test_path is None


def test_existing_test_file_is_sent_as_context(reader, audit, tmp_path, repo_with_tests):
    (repo_with_tests / "tests" / "test_app.py").write_text("def test_old():\n    assert True\n")
    agent, provider, _ = make_agent(reader, audit, tmp_path, plan_json())
    result = agent.create_test_plan(QARequest(target_paths=["src/app.py"]))
    assert "<existing_test_file" in provider.calls[-1].prompt
    assert "-def test_old" in result.diff  # reviewer sees the old test would be removed


# ---------- generated code problems ----------


def test_syntax_error_is_not_proposed(reader, audit, tmp_path, repo_with_tests):
    agent, _, approvals = make_agent(reader, audit, tmp_path, plan_json(code="def test_x(:\n"))
    result = agent.create_test_plan(QARequest(target_paths=["src/app.py"]))
    assert result.approval is None
    assert "syntax error" in result.not_proposed_reason
    assert approvals.list() == []


def test_risky_code_is_proposed_with_warnings(reader, audit, tmp_path, repo_with_tests):
    risky = "import subprocess\n\ndef test_x():\n    subprocess.run(['ls'])\n"
    agent, _, _ = make_agent(reader, audit, tmp_path, plan_json(code=risky))
    result = agent.create_test_plan(QARequest(target_paths=["src/app.py"]))
    assert result.approval is not None  # human decides
    assert any("subprocess" in w for w in result.code_check.warnings)


def test_invalid_model_json_is_error(reader, audit, tmp_path, repo_with_tests):
    agent, _, _ = make_agent(reader, audit, tmp_path, "Sure! Here are some tests...")
    with pytest.raises(LLMResponseError):
        agent.create_test_plan(QARequest(target_paths=["src/app.py"]))


# ---------- guard rails ----------


def test_secret_target_is_refused_before_llm_call(reader, audit, tmp_path, repo_with_tests):
    agent, provider, _ = make_agent(reader, audit, tmp_path, plan_json())
    with pytest.raises(AccessDeniedError):
        agent.create_test_plan(QARequest(target_paths=[".env"]))
    assert provider.calls == []


@pytest.mark.parametrize("bad", ["src/app.py", "tests/helpers.py", ".env", "tests/test_x.txt"])
def test_agent_may_only_write_test_files(reader, audit, tmp_path, repo_with_tests, bad):
    agent, provider, _ = make_agent(reader, audit, tmp_path, plan_json())
    with pytest.raises(WorkspaceError):
        agent.create_test_plan(QARequest(target_paths=["src/app.py"], test_path=bad))
    assert provider.calls == []


def test_missing_tests_folder_fails_before_llm_call(reader, audit, tmp_path):
    agent, provider, _ = make_agent(reader, audit, tmp_path, plan_json())
    with pytest.raises(PathNotFoundError):
        agent.create_test_plan(QARequest(target_paths=["src/app.py"]))
    assert provider.calls == []


def test_default_mock_is_rejected(reader, audit, tmp_path):
    approvals = ApprovalService(ApprovalStore(tmp_path / "a.db"), audit)
    writer = WorkspaceWriter("repo", reader.guard, audit, approvals, backup_root=tmp_path / "b")
    agent = QAAgent("repo", reader, writer, LLMService(MockProvider(), audit), audit, 60_000)
    with pytest.raises(LLMUnavailableError, match="real model"):
        agent.create_test_plan(QARequest(requirement="anything", propose_file=False))


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"requirement": "   "}, {"requirement": "x", "propose_file": True}, {"target_paths": ["a"] * 6}],
)
def test_request_validation(kwargs):
    with pytest.raises(ValueError):
        QARequest(**kwargs)


# ---------- helpers ----------


@pytest.mark.parametrize(
    ("path", "hint"),
    [("src/app.py", "app"), ("src/pkg/mod.py", "pkg.mod"), ("app/main.py", "app.main"), ("src/pkg/__init__.py", "pkg")],
)
def test_import_hint(path, hint):
    assert import_hint(path) == hint


def test_parse_plan_accepts_markdown_fences():
    assert len(parse_model_plan(f"```json\n{plan_json()}\n```").scenarios) == 2


def test_parse_plan_rejects_bad_scenario_type():
    bad = plan_json(scenarios=[{"id": "1", "title": "t", "type": "vibes", "priority": "high"}])
    with pytest.raises(LLMResponseError):
        parse_model_plan(bad)


# ---------- API ----------


def make_client(sample_repo: Path, tmp_path: Path, answer: str | None = None) -> TestClient:
    settings = Settings(
        _env_file=None,
        workspace_roots=[sample_repo],
        audit_log_path=tmp_path / "logs" / "audit.jsonl",
        approvals_db_path=tmp_path / "data" / "a.db",
        backup_dir=tmp_path / "data" / "backups",
    )
    app = create_app(settings)
    if answer is not None:
        app.state.llm.provider = MockProvider(lambda r: answer)
    return TestClient(app)


def test_api_full_flow(repo_with_tests: Path, tmp_path: Path):
    client = make_client(repo_with_tests, tmp_path, plan_json())
    response = client.post("/workspaces/repo/agents/qa/test-plan", json={"target_paths": ["src/app.py"]})
    assert response.status_code == 200, response.text
    approval_id = response.json()["approval"]["id"]

    assert client.post(f"/approvals/{approval_id}/approve").status_code == 200
    assert client.post(f"/approvals/{approval_id}/apply").status_code == 200
    assert (repo_with_tests / "tests" / "test_app.py").read_text() == GOOD_CODE


def test_api_default_mock_is_503(sample_repo: Path, tmp_path: Path):
    client = make_client(sample_repo, tmp_path)
    response = client.post(
        "/workspaces/repo/agents/qa/test-plan", json={"requirement": "x", "propose_file": False}
    )
    assert response.status_code == 503


def test_api_validation_422(sample_repo: Path, tmp_path: Path):
    client = make_client(sample_repo, tmp_path, plan_json())
    assert client.post("/workspaces/repo/agents/qa/test-plan", json={}).status_code == 422

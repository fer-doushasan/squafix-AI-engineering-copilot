"""Test-report history (SQLite) and LLM failure analysis (mock LLM, real pytest runs)."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.assistant.failures import candidate_paths
from squafix.core.config import Settings
from squafix.execution import ReportStore
from squafix.execution.test_runner import FailedTest, TestRunReport
from squafix.llm import MockProvider
from squafix.main import create_app

FAILING = "def test_ok():\n    assert True\n\ndef test_bad():\n    assert 2 + 2 == 5, 'math is broken'\n"


def report(approval_id: str = "a" * 32, status: str = "failed", failures=None) -> TestRunReport:
    return TestRunReport(
        approval_id=approval_id, status=status, exit_code=1, duration_ms=10, command=["python"],
        total=2, passed=1, failed=1, errors=0, skipped=0,
        failures=failures if failures is not None else [
            FailedTest(name="tests.test_fail::test_bad", kind="failure", message="assert 4 == 5")
        ],
        stdout_tail="1 failed", stderr_tail="", output_truncated=False,
    )


# ---------- store ----------


def test_store_save_get_list(tmp_path: Path):
    store = ReportStore(tmp_path / "db.sqlite")
    store.save("ws", report("a" * 32))
    store.save("ws", report("b" * 32, status="passed"))
    store.save("other", report("c" * 32))

    ws, loaded = store.get("a" * 32)
    assert ws == "ws" and loaded.failures[0].message == "assert 4 == 5"
    assert [r.approval_id for r in store.list("ws")] == ["b" * 32, "a" * 32]  # newest first
    assert store.get("d" * 32) is None


def test_store_survives_restart(tmp_path: Path):
    ReportStore(tmp_path / "db.sqlite").save("ws", report())
    assert ReportStore(tmp_path / "db.sqlite").get("a" * 32) is not None


@pytest.mark.parametrize(
    ("name", "first"),
    [("tests.test_fail::test_bad", "tests/test_fail.py"),
     ("tests.test_x.TestCls::test_y", "tests/test_x/TestCls.py")],
)
def test_candidate_paths(name: str, first: str):
    paths = candidate_paths(name)
    assert paths[0] == first
    assert "tests/test_fail.py" in paths or "tests/test_x.py" in paths


# ---------- end to end via API ----------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_fail.py").write_text(FAILING)
    (root / ".env").write_text("TOKEN=super-secret\n")
    return root


@pytest.fixture
def client_and_mock(repo: Path, tmp_path: Path):
    settings = Settings(
        _env_file=None, workspace_roots=[repo], test_python=sys.executable,
        audit_log_path=tmp_path / "logs" / "a.jsonl", approvals_db_path=tmp_path / "data" / "a.db",
    )
    app = create_app(settings)
    mock = MockProvider(lambda r: "Root cause: the test expects 2+2 == 5; fix the assertion.")
    app.state.llm.provider = mock
    return TestClient(app), mock


def run_tests(client: TestClient) -> str:
    approval_id = client.post("/workspaces/proj/tests/runs", json={"paths": ["tests"]}).json()["approval"]["id"]
    client.post(f"/approvals/{approval_id}/approve")
    assert client.post(f"/approvals/{approval_id}/apply").json()["status"] == "failed"
    return approval_id


def test_run_is_saved_and_listed(client_and_mock):
    client, _ = client_and_mock
    approval_id = run_tests(client)

    history = client.get("/workspaces/proj/tests/reports").json()
    assert [h["approval_id"] for h in history] == [approval_id]
    assert history[0]["failed"] == 1

    full = client.get(f"/tests/reports/{approval_id}").json()
    assert full["failures"][0]["name"].endswith("test_bad")


def test_analyze_sends_failure_and_test_file_but_no_secrets(client_and_mock):
    client, mock = client_and_mock
    approval_id = run_tests(client)

    response = client.post(f"/tests/reports/{approval_id}/analyze")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["analysis"].startswith("Root cause")
    assert body["files_used"] == ["tests/test_fail.py"]

    prompt = mock.calls[-1].prompt
    assert "math is broken" in prompt and "def test_bad" in prompt
    assert "super-secret" not in prompt


def test_analyze_unknown_report_404(client_and_mock):
    client, _ = client_and_mock
    assert client.post(f"/tests/reports/{'0' * 32}/analyze").status_code == 404
    assert client.get(f"/tests/reports/{'0' * 32}").status_code == 404


def test_analyze_passing_run_400(client_and_mock, repo: Path):
    client, mock = client_and_mock
    (repo / "tests" / "test_fail.py").write_text("def test_ok():\n    assert True\n")
    approval_id = client.post("/workspaces/proj/tests/runs", json={}).json()["approval"]["id"]
    client.post(f"/approvals/{approval_id}/approve")
    client.post(f"/approvals/{approval_id}/apply")
    assert client.post(f"/tests/reports/{approval_id}/analyze").status_code == 400
    assert mock.calls == []


def test_reports_unknown_workspace_404(client_and_mock):
    client, _ = client_and_mock
    assert client.get("/workspaces/nope/tests/reports").status_code == 404

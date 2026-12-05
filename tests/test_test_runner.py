"""Test runner tests. These run REAL pytest subprocesses on tiny throwaway repos in tmp_path."""

import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.execution import TestRunIn, TestRunner
from squafix.execution.test_runner import parse_junit
from squafix.main import create_app
from squafix.permissions import (
    ApprovalRequiredError,
    ApprovalService,
    ApprovalStateError,
    ApprovalStatus,
    ApprovalStore,
)
from squafix.workspace import AccessDeniedError, AccessPolicy, PathNotFoundError, WorkspaceError, WorkspaceGuard

PASSING = "def test_one():\n    assert 1 + 1 == 2\n\ndef test_two():\n    assert 'a'.upper() == 'A'\n"
FAILING = (
    "import pytest\n\n"
    "def test_ok():\n    assert True\n\n"
    "def test_bad():\n    assert 2 + 2 == 5, 'math is broken'\n\n"
    "@pytest.mark.skip(reason='later')\ndef test_skipped():\n    pass\n"
)
ENV_PROBE = (
    "import os\n\n"
    "def test_no_secrets_in_env():\n"
    "    leaked = [k for k in os.environ if 'TOKEN' in k or 'API_KEY' in k or k.startswith('SQUAFIX_')]\n"
    "    assert leaked == [], leaked\n"
)
SLOW = "import time\n\ndef test_hangs():\n    time.sleep(60)\n"


@pytest.fixture
def mini_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "mini"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_pass.py").write_text(PASSING)
    (repo / "tests" / "test_fail.py").write_text(FAILING)
    (repo / ".env").write_text("TOKEN=x\n")
    return repo


@pytest.fixture
def approvals(tmp_path: Path, audit: AuditLogger) -> ApprovalService:
    return ApprovalService(ApprovalStore(tmp_path / "data" / "a.db"), audit, ttl=timedelta(minutes=30))


def make_runner(repo: Path, audit: AuditLogger, approvals: ApprovalService, timeout: int = 60) -> TestRunner:
    return TestRunner(
        "mini", WorkspaceGuard(repo, AccessPolicy()), audit, approvals,
        python=sys.executable, default_timeout=timeout, output_chars=5_000,
    )


def approved_run(runner: TestRunner, **kwargs) -> str:
    proposal = runner.propose(TestRunIn(**kwargs))
    runner.approvals.approve(proposal.approval.id)
    return proposal.approval.id


# ---------- propose ----------


def test_propose_runs_nothing_and_shows_exact_command(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    proposal = runner.propose(TestRunIn(paths=["tests/test_pass.py"], keyword="one", max_failures=3))

    assert proposal.approval.status is ApprovalStatus.PENDING
    assert proposal.approval.action.level == "execute"
    assert proposal.command[:3] == [sys.executable, "-m", "pytest"]
    assert "-p" in proposal.command and "no:cacheprovider" in proposal.command
    assert proposal.command[-4:] == ["tests/test_pass.py", "-k", "one", "--maxfail=3"]


@pytest.mark.parametrize(
    ("paths", "error"),
    [
        (["../outside"], AccessDeniedError),
        ([".env"], AccessDeniedError),
        (["missing_tests"], PathNotFoundError),
        (["--rootdir=/"], WorkspaceError),
    ],
)
def test_propose_rejects_bad_paths(mini_repo, audit, approvals, paths, error):
    with pytest.raises(error):
        make_runner(mini_repo, audit, approvals).propose(TestRunIn(paths=paths))
    assert approvals.list() == []


@pytest.mark.parametrize("expr", ["-x", "a; rm -rf /", "$(whoami)", "a`b`", "x' or '1", "a|b"])
def test_unsafe_keyword_rejected(expr):
    with pytest.raises(ValueError):
        TestRunIn(keyword=expr)


def test_safe_keyword_accepted():
    assert TestRunIn(keyword="login and not (slow or flaky)").keyword


# ---------- run: needs approval ----------


def test_run_without_approval_is_refused(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    proposal = runner.propose(TestRunIn(paths=["tests/test_pass.py"]))
    with pytest.raises(ApprovalStateError, match="pending"):
        runner.run(proposal.approval.id)


def test_run_is_single_use(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    approval_id = approved_run(runner, paths=["tests/test_pass.py"])
    runner.run(approval_id)
    with pytest.raises(ApprovalStateError, match="consumed"):
        runner.run(approval_id)


def test_authorize_without_id_is_refused(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    proposal = runner.propose(TestRunIn())
    with pytest.raises(ApprovalRequiredError):
        approvals.authorize(proposal.approval.action, None)


# ---------- run: real pytest ----------


def test_passing_run_report(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    report = runner.run(approved_run(runner, paths=["tests/test_pass.py"]))
    assert report.status == "passed"
    assert report.exit_code == 0
    assert (report.total, report.passed, report.failed) == (2, 2, 0)
    assert report.failures == []


def test_failing_run_report(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    report = runner.run(approved_run(runner, paths=["tests"]))
    assert report.status == "failed"
    assert (report.total, report.passed, report.failed, report.skipped) == (5, 3, 1, 1)
    assert report.failures[0].name.endswith("test_bad")
    assert "math is broken" in report.failures[0].message


def test_keyword_filter(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    report = runner.run(approved_run(runner, paths=["tests"], keyword="one"))
    assert (report.total, report.passed) == (1, 1)


def test_no_tests_status(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    report = runner.run(approved_run(runner, paths=["tests"], keyword="does_not_match_anything"))
    assert report.status == "no_tests"


def test_secrets_are_scrubbed_from_env(mini_repo, audit, approvals, monkeypatch):
    (mini_repo / "tests" / "test_env.py").write_text(ENV_PROBE)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    monkeypatch.setenv("MY_API_KEY", "sk-secret")
    monkeypatch.setenv("SQUAFIX_LLM_PROVIDER", "claude_code")
    runner = make_runner(mini_repo, audit, approvals)
    report = runner.run(approved_run(runner, paths=["tests/test_env.py"]))
    assert report.status == "passed", report.failures


def test_run_leaves_no_cache_in_repo(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    runner.run(approved_run(runner, paths=["tests"]))
    assert not (mini_repo / ".pytest_cache").exists()
    assert not list(mini_repo.rglob("__pycache__"))


def test_timeout_kills_run(mini_repo, audit, approvals):
    (mini_repo / "tests" / "test_slow.py").write_text(SLOW)
    runner = make_runner(mini_repo, audit, approvals, timeout=2)
    report = runner.run(approved_run(runner, paths=["tests/test_slow.py"]))
    assert report.status == "timeout"
    assert report.exit_code is None
    assert report.duration_ms < 15_000


def test_output_is_truncated(mini_repo, audit, approvals):
    noisy = "def test_noisy():\n    print('x' * 20000)\n    assert False\n"
    (mini_repo / "tests" / "test_noisy.py").write_text(noisy)
    runner = make_runner(mini_repo, audit, approvals)
    report = runner.run(approved_run(runner, paths=["tests/test_noisy.py"]))
    assert report.output_truncated is True
    assert len(report.stdout_tail) <= 5_000 + 20


def test_missing_python_is_clear_error(mini_repo, audit, approvals):
    runner = TestRunner("mini", WorkspaceGuard(mini_repo), audit, approvals,
                        python="/no/such/python", default_timeout=30, output_chars=1000)
    with pytest.raises(WorkspaceError, match="could not start python"):
        runner.run(approved_run(runner, paths=["tests"]))


def test_run_is_audited(mini_repo, audit, approvals):
    runner = make_runner(mini_repo, audit, approvals)
    runner.run(approved_run(runner, paths=["tests/test_pass.py"]))
    event = audit.read_events()[-1]
    assert event.action == "tests.run" and "status=passed" in event.reason


def test_prefers_workspace_venv(mini_repo, audit, approvals):
    fake = mini_repo / ".venv" / "bin" / "python"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    runner = TestRunner("mini", WorkspaceGuard(mini_repo), audit, approvals,
                        python=None, default_timeout=30, output_chars=1000)
    assert runner.python == str(fake)


# ---------- junit parsing ----------


def test_parse_junit_missing_or_broken(tmp_path: Path):
    assert parse_junit(tmp_path / "nope.xml")[0]["total"] == 0
    broken = tmp_path / "broken.xml"
    broken.write_text("<not xml")
    assert parse_junit(broken)[0]["total"] == 0


# ---------- API ----------


def test_api_propose_approve_apply(mini_repo: Path, tmp_path: Path):
    settings = Settings(
        _env_file=None,
        workspace_roots=[mini_repo],
        test_python=sys.executable,
        audit_log_path=tmp_path / "logs" / "audit.jsonl",
        approvals_db_path=tmp_path / "data" / "a.db",
    )
    client = TestClient(create_app(settings))

    proposed = client.post("/workspaces/mini/tests/runs", json={"paths": ["tests/test_pass.py"]})
    assert proposed.status_code == 201, proposed.text
    approval_id = proposed.json()["approval"]["id"]
    assert "pytest" in proposed.json()["command"]

    assert client.post(f"/approvals/{approval_id}/apply").status_code == 409  # not approved yet
    client.post(f"/approvals/{approval_id}/approve")
    report = client.post(f"/approvals/{approval_id}/apply")
    assert report.status_code == 200, report.text
    assert report.json()["status"] == "passed"
    assert report.json()["passed"] == 2

    assert client.post("/workspaces/mini/tests/runs", json={"paths": [".env"]}).status_code == 403
    assert client.post("/workspaces/mini/tests/runs", json={"keyword": "a;b"}).status_code == 422

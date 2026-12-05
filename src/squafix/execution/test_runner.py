"""Approved pytest runs (EXECUTE level).

Never a free-form shell command: the command is always
    <python> -m pytest -q -p no:cacheprovider --color=no --junitxml=<tmp> [validated args]
built from validated fields, run WITHOUT a shell, with a timeout that kills the
whole process group, a scrubbed environment, and size-limited output.

Note: running tests executes the repository's own test and conftest code.
That is exactly why every run needs an approval of the exact command line.
"""

import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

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
from squafix.workspace import WorkspaceError, WorkspaceGuard

if TYPE_CHECKING:
    from squafix.execution.report_store import ReportStore

logger = get_logger(__name__)

TESTS_RUN_KIND = "tests.run"
SAFE_EXPRESSION = re.compile(r"^[A-Za-z0-9_\-\.\[\] ()]+$")  # for -k / -m
SECRET_ENV_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "AUTH")
MAX_FAILURES_LISTED = 50
MAX_MESSAGE_CHARS = 2_000


# --- models ------------------------------------------------------------------


class TestRunIn(BaseModel):
    __test__ = False  # tell pytest this is not a test class

    paths: list[str] = Field(default_factory=list, max_length=20, description="Test files/folders; empty = whole repo")
    keyword: str | None = Field(default=None, max_length=200, description="pytest -k expression")
    markers: str | None = Field(default=None, max_length=200, description="pytest -m expression")
    max_failures: int | None = Field(default=None, ge=1, le=1000, description="pytest --maxfail")
    timeout_seconds: int | None = Field(default=None, ge=10, le=1800)
    requested_by: str = Field(default="user", min_length=1, max_length=100)

    @field_validator("keyword", "markers")
    @classmethod
    def _safe_expression(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value.startswith("-") or not SAFE_EXPRESSION.match(value):
            raise ValueError("only letters, digits, spaces, _ - . [ ] ( ) are allowed")
        return value


class TestRunPayload(BaseModel):
    __test__ = False  # tell pytest this is not a test class

    """Stored inside the approval; this exact command is what the user approves."""

    model_config = ConfigDict(extra="forbid")

    python: str
    pytest_args: list[str]
    timeout_seconds: int


class TestRunProposal(BaseModel):
    __test__ = False  # tell pytest this is not a test class

    approval: ApprovalRequest
    command: list[str]  # shown to the human before approving


class FailedTest(BaseModel):
    name: str
    kind: Literal["failure", "error"]
    message: str


class TestRunReport(BaseModel):
    __test__ = False  # tell pytest this is not a test class

    approval_id: str
    status: Literal["passed", "failed", "no_tests", "error", "timeout"]
    exit_code: int | None
    duration_ms: int
    command: list[str]
    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    failures: list[FailedTest]
    stdout_tail: str
    stderr_tail: str
    output_truncated: bool


# --- runner --------------------------------------------------------------------


class TestRunner:
    __test__ = False  # tell pytest this is not a test class

    def __init__(
        self,
        workspace_id: str,
        guard: WorkspaceGuard,
        audit: AuditLogger,
        approvals: ApprovalService,
        python: str | None,
        default_timeout: int,
        output_chars: int,
        reports: "ReportStore | None" = None,
    ) -> None:
        self.reports = reports  # optional history (M5.2)
        self.workspace_id = workspace_id
        self.guard = guard
        self.audit = audit
        self.approvals = approvals
        self.python = python or self._detect_python()
        self.default_timeout = default_timeout
        self.output_chars = output_chars

    # --- propose ---------------------------------------------------------

    def propose(self, req: TestRunIn) -> TestRunProposal:
        """Build and validate the command, then ask for EXECUTE approval. Runs nothing."""
        try:
            args = self._build_args(req)
        except WorkspaceError as exc:
            self.audit.record("tests.propose_run", ",".join(req.paths) or ".", "denied", str(exc))
            raise
        payload = TestRunPayload(
            python=self.python,
            pytest_args=args,
            timeout_seconds=req.timeout_seconds or self.default_timeout,
        )
        action = ProposedAction(
            kind=TESTS_RUN_KIND,
            level=PermissionLevel.EXECUTE,
            workspace_id=self.workspace_id,
            target=" ".join(req.paths) or ".",
            summary=f"Run pytest ({payload.timeout_seconds}s timeout): {' '.join(args) or 'all tests'}",
            payload=payload.model_dump(),
        )
        approval = self.approvals.request(action, req.requested_by)
        return TestRunProposal(approval=approval, command=self._command(payload, "<report.xml>"))

    # --- run -------------------------------------------------------------

    def run(self, approval_id: str) -> TestRunReport:
        req = self.approvals.get(approval_id)
        payload = self._payload(req)
        # Gate: approved + unexpired + unused + identical action; consumed (single use).
        self.approvals.authorize(req.action, approval_id)

        with tempfile.TemporaryDirectory(prefix="squafix-pytest-") as tmp:
            report_xml = Path(tmp) / "report.xml"
            command = self._command(payload, str(report_xml))
            started = time.monotonic()
            exit_code, stdout, stderr, timed_out = self._execute(command, payload.timeout_seconds)
            duration_ms = int((time.monotonic() - started) * 1000)
            totals, failures = parse_junit(report_xml)

        stdout_tail, cut_out = _tail(stdout, self.output_chars)
        stderr_tail, cut_err = _tail(stderr, self.output_chars)
        report = TestRunReport(
            approval_id=approval_id,
            status=_status(exit_code, timed_out),
            exit_code=exit_code,
            duration_ms=duration_ms,
            command=command,
            failures=failures,
            stdout_tail=stdout_tail,
            stderr_tail=stderr_tail,
            output_truncated=cut_out or cut_err,
            **totals,
        )
        if self.reports is not None:
            self.reports.save(self.workspace_id, report)
        self.audit.record(
            "tests.run",
            req.action.target,
            "allowed",
            f"approval {approval_id} status={report.status} total={report.total} failed={report.failed} "
            f"errors={report.errors} ms={duration_ms}",
        )
        logger.info("pytest run %s -> %s", approval_id, report.status)
        return report

    # --- internals -------------------------------------------------------

    def _build_args(self, req: TestRunIn) -> list[str]:
        args: list[str] = []
        for raw in req.paths:
            if raw.startswith("-"):
                raise WorkspaceError(f"path must not start with '-': {raw}")
            real = self.guard.resolve(raw)  # must exist, inside workspace, not secret/ignored
            args.append(self.guard.relative(real))
        if req.keyword:
            args += ["-k", req.keyword]
        if req.markers:
            args += ["-m", req.markers]
        if req.max_failures:
            args.append(f"--maxfail={req.max_failures}")
        return args

    def _command(self, payload: TestRunPayload, junit_path: str) -> list[str]:
        return [
            payload.python, "-m", "pytest",
            "-q", "-p", "no:cacheprovider", "--color=no",
            f"--junitxml={junit_path}",
            *payload.pytest_args,
        ]

    def _payload(self, req: ApprovalRequest) -> TestRunPayload:
        if req.action.kind != TESTS_RUN_KIND:
            raise UnsupportedActionError(f"not a test run: '{req.action.kind}'")
        if req.action.workspace_id != self.workspace_id:
            raise ActionMismatchError("approval belongs to a different workspace")
        try:
            return TestRunPayload.model_validate(req.action.payload)
        except ValidationError:
            raise UnsupportedActionError("malformed tests.run payload") from None

    def _execute(self, command: list[str], timeout: int) -> tuple[int | None, str, str, bool]:
        try:
            proc = subprocess.Popen(
                command,
                cwd=self.guard.root,
                env=_scrubbed_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=True,  # own process group, so a timeout kills children too
            )
        except OSError as exc:
            self.audit.record("tests.run", " ".join(command[:3]), "error", type(exc).__name__)
            raise WorkspaceError(f"could not start python '{command[0]}': {type(exc).__name__}") from None
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return proc.returncode, stdout, stderr, False
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            stdout, stderr = proc.communicate()
            return None, stdout, stderr, True

    def _detect_python(self) -> str:
        """Prefer the repo's own virtualenv (it has the repo's dependencies)."""
        for candidate in (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe"):
            path = self.guard.root / candidate
            if path.is_file():
                return str(path)  # not resolved: a venv python is a symlink by design
        return sys.executable


# --- helpers -------------------------------------------------------------------


def parse_junit(path: Path) -> tuple[dict[str, int], list[FailedTest]]:
    totals = {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    failures: list[FailedTest] = []
    if not path.is_file():
        return totals, failures
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return totals, failures

    for case in root.iter("testcase"):
        totals["total"] += 1
        name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        problem = case.find("failure")
        kind: Literal["failure", "error"] = "failure"
        if problem is None:
            problem, kind = case.find("error"), "error"
        if problem is not None:
            totals["failed" if kind == "failure" else "errors"] += 1
            if len(failures) < MAX_FAILURES_LISTED:
                text = (problem.get("message") or problem.text or "").strip()
                failures.append(FailedTest(name=name, kind=kind, message=text[:MAX_MESSAGE_CHARS]))
        elif case.find("skipped") is not None:
            totals["skipped"] += 1
        else:
            totals["passed"] += 1
    return totals, failures


def _status(exit_code: int | None, timed_out: bool) -> str:
    if timed_out:
        return "timeout"
    return {0: "passed", 1: "failed", 5: "no_tests"}.get(exit_code, "error")


def _scrubbed_env() -> dict[str, str]:
    """Environment for the test process, without anything that looks like a secret."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not any(hint in name.upper() for hint in SECRET_ENV_HINTS) and not name.startswith("SQUAFIX_")
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # no __pycache__ written into the repo
    return env


def _kill_group(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def _tail(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return "…[truncated]…\n" + text[-limit:], True

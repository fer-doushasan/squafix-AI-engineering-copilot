"""Test-report history and LLM failure analysis (read-only)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request

from squafix.assistant import FailureAnalysis, analyze_failures
from squafix.execution import ReportSummary, TestRunReport
from squafix.workspace import PathNotFoundError, WorkspaceError

router = APIRouter(tags=["reports"])

ApprovalId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


def get_state(request: Request) -> Any:
    return request.app.state


State = Annotated[Any, Depends(get_state)]


@router.get("/workspaces/{workspace_id}/tests/reports", response_model=list[ReportSummary])
def list_reports(
    workspace_id: str, state: State, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> list[ReportSummary]:
    """Past test runs for a workspace, newest first."""
    state.registry.open(workspace_id)  # 404 for unknown workspaces
    return state.registry.reports.list(workspace_id, limit)


@router.get("/tests/reports/{approval_id}", response_model=TestRunReport)
def get_report(approval_id: ApprovalId, state: State) -> TestRunReport:
    found = state.registry.reports.get(approval_id)
    if found is None:
        raise PathNotFoundError(f"no test report for approval {approval_id}")
    return found[1]


@router.post("/tests/reports/{approval_id}/analyze", response_model=FailureAnalysis)
def analyze_report(approval_id: ApprovalId, state: State) -> FailureAnalysis:
    """Ask the LLM to explain the failures (1 LLM call). Read-only: suggests fixes, changes nothing."""
    found = state.registry.reports.get(approval_id)
    if found is None:
        raise PathNotFoundError(f"no test report for approval {approval_id}")
    workspace_id, report = found
    if not report.failures:
        raise WorkspaceError("this run has no failures to analyse")
    reader = state.registry.open(workspace_id)
    return analyze_failures(report, reader, state.llm, workspace_id, state.settings.ask_context_chars)

"""Approved actions: propose -> (approve) -> apply.

POST /workspaces/{id}/changes     proposes a file write; never writes.
POST /workspaces/{id}/tests/runs  proposes a pytest run; never runs.
POST /approvals/{id}/apply        the ONLY endpoint that writes a file or runs a
                                  command, and only with an approved, unused approval.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, status
from pydantic import BaseModel, Field

from squafix.execution import TESTS_RUN_KIND, TestRunIn, TestRunProposal, TestRunReport
from squafix.permissions import ApprovalService, UnsupportedActionError
from squafix.workspace.registry import WorkspaceRegistry
from squafix.workspace.writer import FILE_WRITE_KIND, WorkspaceWriter, WriteProposal, WriteResult

router = APIRouter(tags=["changes"])

ApprovalId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


class FileWriteIn(BaseModel):
    path: str = Field(min_length=1, max_length=1024, examples=["src/app.py"])
    content: str = Field(description="The complete new file content")
    summary: str = Field(min_length=1, max_length=500, examples=["Fix typo in greeting"])
    requested_by: str = Field(default="user", min_length=1, max_length=100)


class DiffOut(BaseModel):
    approval_id: str
    path: str
    diff: str


def get_approvals(request: Request) -> ApprovalService:
    return request.app.state.approvals


def get_registry(request: Request) -> WorkspaceRegistry:
    return request.app.state.registry


Approvals = Annotated[ApprovalService, Depends(get_approvals)]
Registry = Annotated[WorkspaceRegistry, Depends(get_registry)]


def _writer_for(approval_id: str, approvals: ApprovalService, registry: WorkspaceRegistry) -> WorkspaceWriter:
    action = approvals.get(approval_id).action
    if action.kind != FILE_WRITE_KIND:
        raise UnsupportedActionError(f"no executor for '{action.kind}' yet")
    return registry.open_writer(action.workspace_id, approvals)


@router.post(
    "/workspaces/{workspace_id}/changes",
    response_model=WriteProposal,
    status_code=status.HTTP_201_CREATED,
)
def propose_file_write(
    workspace_id: str, body: FileWriteIn, approvals: Approvals, registry: Registry
) -> WriteProposal:
    """Propose writing a file. Returns a pending approval and a diff. Writes nothing."""
    writer = registry.open_writer(workspace_id, approvals)
    return writer.propose(body.path, body.content, body.summary, body.requested_by)


@router.get("/approvals/{approval_id}/diff", response_model=DiffOut)
def approval_diff(approval_id: ApprovalId, approvals: Approvals, registry: Registry) -> DiffOut:
    """What would change if this approval were applied *now*."""
    writer = _writer_for(approval_id, approvals, registry)
    target = approvals.get(approval_id).action.target
    return DiffOut(approval_id=approval_id, path=target, diff=writer.diff(approval_id))


@router.post("/workspaces/{workspace_id}/tests/runs", response_model=TestRunProposal, status_code=status.HTTP_201_CREATED)
def propose_test_run(
    workspace_id: str, body: TestRunIn, approvals: Approvals, registry: Registry
) -> TestRunProposal:
    """Propose running pytest. Returns the exact command and a pending EXECUTE approval. Runs nothing."""
    return registry.open_runner(workspace_id, approvals).propose(body)


@router.post("/approvals/{approval_id}/apply", response_model=WriteResult | TestRunReport)
def apply_approval(approval_id: ApprovalId, approvals: Approvals, registry: Registry) -> WriteResult | TestRunReport:
    """Perform an APPROVED action (single use): a file write or a test run.

    409 if pending / rejected / already used / stale, 410 if expired.
    """
    action = approvals.get(approval_id).action
    if action.kind == FILE_WRITE_KIND:
        return registry.open_writer(action.workspace_id, approvals).apply(approval_id)
    if action.kind == TESTS_RUN_KIND:
        return registry.open_runner(action.workspace_id, approvals).run(approval_id)
    raise UnsupportedActionError(f"no executor for '{action.kind}' yet")

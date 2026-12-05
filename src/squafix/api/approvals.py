"""Approval endpoints: propose, inspect, approve, reject.

Approving does NOT execute anything. Executors (added in later milestones)
must call ApprovalService.authorize() with the approval id; that check
consumes the approval exactly once.
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Path, Query, Request, status
from pydantic import BaseModel, Field

from squafix.permissions import ApprovalRequest, ApprovalService, ApprovalStatus, ProposedAction
from squafix.workspace.errors import PathNotFoundError
from squafix.workspace.registry import WorkspaceRegistry

router = APIRouter(prefix="/approvals", tags=["approvals"])

ApprovalId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$", description="Approval request id")]


class CreateApprovalIn(BaseModel):
    action: ProposedAction
    requested_by: str = Field(default="user", min_length=1, max_length=100)


class DecisionIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


def get_approvals(request: Request) -> ApprovalService:
    return request.app.state.approvals


def get_registry(request: Request) -> WorkspaceRegistry:
    return request.app.state.registry


Approvals = Annotated[ApprovalService, Depends(get_approvals)]
Registry = Annotated[WorkspaceRegistry, Depends(get_registry)]
Decision = Annotated[DecisionIn | None, Body()]


@router.post("", response_model=ApprovalRequest, status_code=status.HTTP_201_CREATED)
def create_approval(body: CreateApprovalIn, approvals: Approvals, registry: Registry) -> ApprovalRequest:
    """Propose a WRITE/EXECUTE action. It stays 'pending' until you decide."""
    if not registry.exists(body.action.workspace_id):
        raise PathNotFoundError(f"unknown workspace id: {body.action.workspace_id}")
    return approvals.request(body.action, requested_by=body.requested_by)


@router.get("", response_model=list[ApprovalRequest])
def list_approvals(
    approvals: Approvals,
    status_filter: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ApprovalRequest]:
    """Newest first. Use ?status=pending to see what is waiting for you."""
    return approvals.list(status=status_filter, limit=limit)


@router.get("/{approval_id}", response_model=ApprovalRequest)
def get_approval(approval_id: ApprovalId, approvals: Approvals) -> ApprovalRequest:
    return approvals.get(approval_id)


@router.post("/{approval_id}/approve", response_model=ApprovalRequest)
def approve(approval_id: ApprovalId, approvals: Approvals, body: Decision = None) -> ApprovalRequest:
    return approvals.approve(approval_id, note=body.note if body else None)


@router.post("/{approval_id}/reject", response_model=ApprovalRequest)
def reject(approval_id: ApprovalId, approvals: Approvals, body: Decision = None) -> ApprovalRequest:
    return approvals.reject(approval_id, note=body.note if body else None)

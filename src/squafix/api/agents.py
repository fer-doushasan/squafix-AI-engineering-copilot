"""Agent endpoints. Agents only PROPOSE; changes still need /approvals/{id}/approve + apply."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from squafix.agents import DevAgent, DevReviewRequest, DevReviewResult, QAAgent, QARequest, QAResult
from squafix.core.config import Settings
from squafix.llm import LLMService
from squafix.permissions import ApprovalService
from squafix.workspace.registry import WorkspaceRegistry

router = APIRouter(prefix="/workspaces/{workspace_id}/agents", tags=["agents"])


def get_state(request: Request) -> Any:
    return request.app.state


State = Annotated[Any, Depends(get_state)]


@router.post("/qa/test-plan", response_model=QAResult)
def qa_test_plan(workspace_id: str, body: QARequest, state: State) -> QAResult:
    """QA Agent: test scenarios + a pytest file proposal (pending approval).

    Nothing is written and no test is run. Review `diff` and `code_check.warnings`,
    then approve and apply via /approvals/{id}/approve and /approvals/{id}/apply.
    """
    registry: WorkspaceRegistry = state.registry
    approvals: ApprovalService = state.approvals
    llm: LLMService = state.llm
    settings: Settings = state.settings

    reader = registry.open(workspace_id)
    agent = QAAgent(
        workspace_id=workspace_id,
        reader=reader,
        writer=registry.open_writer(workspace_id, approvals),
        llm=llm,
        audit=reader.audit,
        max_context_chars=settings.ask_context_chars,
    )
    return agent.create_test_plan(body)


@router.post("/dev/review", response_model=DevReviewResult)
def dev_review(workspace_id: str, body: DevReviewRequest, state: State) -> DevReviewResult:
    """Dev Agent: read-only code review with line-level findings (1 LLM call, changes nothing)."""
    registry: WorkspaceRegistry = state.registry
    settings: Settings = state.settings
    reader = registry.open(workspace_id)
    agent = DevAgent(workspace_id, reader, state.llm, reader.audit, settings.ask_context_chars)
    return agent.review(body)

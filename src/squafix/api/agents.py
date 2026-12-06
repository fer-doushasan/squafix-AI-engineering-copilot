"""Agent endpoints. Agents only PROPOSE; changes still need /approvals/{id}/approve + apply."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from squafix.agents import (
    AgentRunner,
    AgentRunRequest,
    AgentRunResult,
    DevAgent,
    DevReviewRequest,
    DevOpsAgent,
    DevOpsReviewRequest,
    DevOpsReviewResult,
    DevReviewResult,
    OrchestrateRequest,
    OrchestrateResult,
    Orchestrator,
    QAAgent,
    QARequest,
    QAResult,
)
from squafix.assistant import AskRequest, ask_repo
from squafix.core.config import Settings
from squafix.execution import TestRunIn
from squafix.llm import LLMService
from squafix.permissions import ApprovalService
from squafix.workspace.registry import WorkspaceRegistry

router = APIRouter(prefix="/workspaces/{workspace_id}/agents", tags=["agents"])


def get_state(request: Request) -> Any:
    return request.app.state


State = Annotated[Any, Depends(get_state)]


def _qa_agent(workspace_id: str, state: Any) -> QAAgent:
    registry: WorkspaceRegistry = state.registry
    approvals: ApprovalService = state.approvals
    settings: Settings = state.settings
    reader = registry.open(workspace_id)
    return QAAgent(
        workspace_id=workspace_id,
        reader=reader,
        writer=registry.open_writer(workspace_id, approvals),
        llm=state.llm,
        audit=reader.audit,
        max_context_chars=settings.ask_context_chars,
    )


def _dev_agent(workspace_id: str, state: Any) -> DevAgent:
    reader = state.registry.open(workspace_id)
    return DevAgent(workspace_id, reader, state.llm, reader.audit, state.settings.ask_context_chars)


def _devops_agent(workspace_id: str, state: Any) -> DevOpsAgent:
    reader = state.registry.open(workspace_id)
    return DevOpsAgent(workspace_id, reader, state.llm, reader.audit, state.settings.ask_context_chars)


@router.post("/qa/test-plan", response_model=QAResult)
def qa_test_plan(workspace_id: str, body: QARequest, state: State) -> QAResult:
    """QA Agent: test scenarios + a pytest file proposal (pending approval).

    Nothing is written and no test is run. Review `diff` and `code_check.warnings`,
    then approve and apply via /approvals/{id}/approve and /approvals/{id}/apply.
    """
    return _qa_agent(workspace_id, state).create_test_plan(body)


@router.post("/dev/review", response_model=DevReviewResult)
def dev_review(workspace_id: str, body: DevReviewRequest, state: State) -> DevReviewResult:
    """Dev Agent: read-only code review with line-level findings (1 LLM call, changes nothing)."""
    return _dev_agent(workspace_id, state).review(body)


@router.post("/devops/review", response_model=DevOpsReviewResult)
def devops_review(workspace_id: str, body: DevOpsReviewRequest, state: State) -> DevOpsReviewResult:
    """DevOps Agent: read-only review of Dockerfiles, compose files and GitHub workflows.

    Static checks always run (free). `use_llm=true` (default) adds 1 LLM call for a deeper
    review. Empty `paths` = find those files automatically. Nothing is built or changed.
    """
    return _devops_agent(workspace_id, state).review(body)


@router.post("/run", response_model=AgentRunResult)
def agent_run(workspace_id: str, body: AgentRunRequest, state: State) -> AgentRunResult:
    """Agent mode: work towards a goal in several steps (1 LLM call per step, max 12).

    Tools: list_dir, read_file, search, devops_check (read-only), propose_change and
    propose_test_run (PENDING approvals only), finish. Nothing is written or run here;
    every proposal still needs /approvals/{id}/approve and /approvals/{id}/apply.
    """
    registry: WorkspaceRegistry = state.registry
    approvals: ApprovalService = state.approvals
    reader = registry.open(workspace_id)
    writer = registry.open_writer(workspace_id, approvals)
    runner = registry.open_runner(workspace_id, approvals)
    return AgentRunner(
        workspace_id=workspace_id,
        reader=reader,
        llm=state.llm,
        audit=reader.audit,
        propose_write=lambda path, content, summary: writer.propose(path, content, summary, requested_by="agent"),
        propose_tests=runner.propose,
        max_context_chars=state.settings.ask_context_chars,
    ).run(body)


@router.post("/orchestrate", response_model=OrchestrateResult)
def orchestrate(workspace_id: str, body: OrchestrateRequest, state: State) -> OrchestrateResult:
    """AI Orchestrator: route a plain-language request to ONE agent action (1 LLM call).

    Actions: ask, qa_test_plan, dev_review, devops_review, test_run (or clarify).

    `dispatch=false` (default) returns the chosen action and its parameters only.
    `dispatch=true` also runs that agent, which only proposes: a test file or a test
    run becomes a *pending* approval. Nothing is written or executed here.
    """
    registry: WorkspaceRegistry = state.registry
    llm: LLMService = state.llm
    reader = registry.open(workspace_id)

    def ask(req: BaseModel) -> BaseModel:
        assert isinstance(req, AskRequest)
        return ask_repo(workspace_id, req, reader, llm, state.settings.ask_context_chars)

    def qa(req: BaseModel) -> BaseModel:
        assert isinstance(req, QARequest)
        return _qa_agent(workspace_id, state).create_test_plan(req)

    def dev(req: BaseModel) -> BaseModel:
        assert isinstance(req, DevReviewRequest)
        return _dev_agent(workspace_id, state).review(req)

    def devops(req: BaseModel) -> BaseModel:
        assert isinstance(req, DevOpsReviewRequest)
        return _devops_agent(workspace_id, state).review(req)

    def test_run(req: BaseModel) -> BaseModel:
        assert isinstance(req, TestRunIn)
        return registry.open_runner(workspace_id, state.approvals).propose(req)  # proposes; runs nothing

    handlers = {"ask": ask, "qa_test_plan": qa, "dev_review": dev, "devops_review": devops,
                "test_run": test_run}
    return Orchestrator(workspace_id, reader, llm, reader.audit, handlers).route(body)

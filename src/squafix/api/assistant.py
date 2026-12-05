"""Assistant endpoints: ask questions about a workspace (read-only)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from squafix.assistant import AskRequest, AskResponse, ask_repo
from squafix.core.config import Settings
from squafix.llm import LLMService
from squafix.workspace.registry import WorkspaceRegistry

router = APIRouter(tags=["assistant"])


class LLMStatus(BaseModel):
    provider: str
    calls_today: int | None  # None when no limit applies (mock)
    daily_limit: int | None


def get_llm(request: Request) -> LLMService:
    return request.app.state.llm


def get_registry(request: Request) -> WorkspaceRegistry:
    return request.app.state.registry


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


LLM = Annotated[LLMService, Depends(get_llm)]
Registry = Annotated[WorkspaceRegistry, Depends(get_registry)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]


@router.post("/workspaces/{workspace_id}/ask", response_model=AskResponse)
def ask(workspace_id: str, body: AskRequest, llm: LLM, registry: Registry, settings: AppSettings) -> AskResponse:
    """Ask a question about the repository. Read-only: nothing is changed.

    Context = repo summary + file tree + README + the files you list in `paths`.
    Secret and ignored files are refused by the workspace guard and never sent.
    """
    reader = registry.open(workspace_id)
    return ask_repo(workspace_id, body, reader, llm, settings.ask_context_chars)


@router.get("/llm/status", response_model=LLMStatus)
def llm_status(llm: LLM) -> LLMStatus:
    limiter = llm.limiter
    return LLMStatus(
        provider=llm.provider.name,
        calls_today=limiter.used_today() if limiter else None,
        daily_limit=limiter.limit if limiter else None,
    )

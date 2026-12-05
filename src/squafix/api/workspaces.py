"""Read-only workspace endpoints. There is no POST/PUT/DELETE on purpose."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from squafix.analysis import RepoSummary, summarize_repo
from squafix.workspace import DirEntry, FileContent
from squafix.workspace.registry import WorkspaceInfo, WorkspaceRegistry

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


def get_registry(request: Request) -> WorkspaceRegistry:
    return request.app.state.registry


Registry = Annotated[WorkspaceRegistry, Depends(get_registry)]


@router.get("", response_model=list[WorkspaceInfo])
def list_workspaces(registry: Registry) -> list[WorkspaceInfo]:
    """Approved workspaces (from SQUAFIX_WORKSPACE_ROOTS)."""
    return registry.list()


@router.get("/{workspace_id}/files", response_model=list[DirEntry])
def list_files(
    workspace_id: str,
    registry: Registry,
    path: Annotated[str, Query(max_length=1024, description="Folder path relative to the workspace root")] = ".",
) -> list[DirEntry]:
    """One folder's visible contents (secrets and ignored folders are hidden)."""
    return registry.open(workspace_id).list_dir(path)


@router.get("/{workspace_id}/file", response_model=FileContent)
def read_file(
    workspace_id: str,
    registry: Registry,
    path: Annotated[str, Query(min_length=1, max_length=1024, description="File path relative to the workspace root")],
) -> FileContent:
    """Text content of one file (403 for secrets, 413 too large, 415 binary)."""
    return registry.open(workspace_id).read_text(path)


@router.get("/{workspace_id}/summary", response_model=RepoSummary)
def repo_summary(workspace_id: str, registry: Registry) -> RepoSummary:
    """Languages, tooling and size overview — built from file names only."""
    return summarize_repo(workspace_id, registry.open(workspace_id))

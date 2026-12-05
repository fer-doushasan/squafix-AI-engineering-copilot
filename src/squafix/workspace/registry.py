"""Give each approved workspace root a short, URL-friendly id.

The API never accepts a raw root path from the client — only an id that
maps to a root the user approved in settings.
"""

import re
from pathlib import Path

from pydantic import BaseModel

from squafix.core.config import Settings
from squafix.execution.report_store import ReportStore
from squafix.execution.test_runner import TestRunner
from squafix.permissions import ApprovalService
from squafix.workspace.errors import PathNotFoundError
from squafix.workspace.reader import WorkspaceReader, open_workspace
from squafix.workspace.writer import WorkspaceWriter


class WorkspaceInfo(BaseModel):
    id: str
    root: str
    available: bool  # False if the folder no longer exists


class WorkspaceRegistry:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.reports = ReportStore(settings.approvals_db_path)  # test-run history (M5.2)
        self._roots: dict[str, Path] = {}
        for root in settings.workspace_roots:
            resolved = Path(root).expanduser().resolve()
            if resolved in self._roots.values():
                continue  # same folder listed twice
            self._roots[self._unique_id(resolved.name)] = resolved

    def list(self) -> list[WorkspaceInfo]:
        return [
            WorkspaceInfo(id=ws_id, root=str(root), available=root.is_dir())
            for ws_id, root in self._roots.items()
        ]

    def exists(self, workspace_id: str) -> bool:
        return workspace_id in self._roots

    def open(self, workspace_id: str) -> WorkspaceReader:
        root = self._roots.get(workspace_id)
        if root is None:
            raise PathNotFoundError(f"unknown workspace id: {workspace_id}")
        if not root.is_dir():
            raise PathNotFoundError(f"workspace folder is missing: {workspace_id}")
        return open_workspace(root, self._settings)

    def open_writer(self, workspace_id: str, approvals: ApprovalService) -> WorkspaceWriter:
        """Writer for an approved workspace. Every write still needs an approval."""
        reader = self.open(workspace_id)
        return WorkspaceWriter(
            workspace_id=workspace_id,
            guard=reader.guard,
            audit=reader.audit,
            approvals=approvals,
            backup_root=self._settings.backup_dir,
        )

    def open_runner(self, workspace_id: str, approvals: ApprovalService) -> TestRunner:
        """Test runner for an approved workspace. Every run needs an EXECUTE approval."""
        reader = self.open(workspace_id)
        return TestRunner(
            workspace_id=workspace_id,
            guard=reader.guard,
            audit=reader.audit,
            approvals=approvals,
            python=self._settings.test_python,
            default_timeout=self._settings.test_timeout_seconds,
            output_chars=self._settings.test_output_chars,
            reports=self.reports,
        )

    def _unique_id(self, folder_name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", folder_name.lower()).strip("-") or "workspace"
        candidate, n = base, 2
        while candidate in self._roots:
            candidate, n = f"{base}-{n}", n + 1
        return candidate

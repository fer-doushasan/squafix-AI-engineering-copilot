"""FastAPI entry point for SQUAFIX."""

from datetime import timedelta

from fastapi import FastAPI
from pydantic import BaseModel

from squafix import __version__
from squafix.api.approvals import router as approvals_router
from squafix.api.errors import register_error_handlers
from squafix.api.workspaces import router as workspaces_router
from squafix.core.audit import AuditLogger
from squafix.core.config import Settings, get_settings
from squafix.core.logging import get_logger, setup_logging
from squafix.permissions import ApprovalService, ApprovalStore
from squafix.workspace.registry import WorkspaceRegistry

logger = get_logger(__name__)


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    env: str


def create_app(settings: Settings | None = None) -> FastAPI:
    """App factory: build a fresh FastAPI app (lets tests inject settings)."""
    settings = settings or get_settings()
    setup_logging(settings.log_level)

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description="AI-Powered Engineering Copilot — Build. Test. Deploy. Evolve.",
    )

    app.state.settings = settings
    app.state.registry = WorkspaceRegistry(settings)
    app.state.approvals = ApprovalService(
        store=ApprovalStore(settings.approvals_db_path),
        audit=AuditLogger(settings.audit_log_path),
        ttl=timedelta(minutes=settings.approval_ttl_minutes),
    )
    register_error_handlers(app)
    app.include_router(workspaces_router)
    app.include_router(approvals_router)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            app=settings.app_name,
            version=__version__,
            env=settings.env,
        )

    logger.info(
        "SQUAFIX app created (env=%s, approved workspaces=%d)",
        settings.env,
        len(app.state.registry.list()),
    )
    return app


app = create_app()

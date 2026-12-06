"""FastAPI entry point for SQUAFIX."""

from datetime import timedelta

from fastapi import FastAPI
from pydantic import BaseModel

from squafix import __version__
from squafix.api.agents import router as agents_router
from squafix.api.approvals import router as approvals_router
from squafix.api.assistant import router as assistant_router
from squafix.api.changes import router as changes_router
from squafix.api.errors import register_error_handlers
from squafix.api.reports import router as reports_router
from squafix.api.workspaces import router as workspaces_router
from squafix.core.audit import AuditLogger
from squafix.core.auth import install_auth
from squafix.core.config import Settings, get_settings
from squafix.core.logging import get_logger, setup_logging
from squafix.llm import build_llm_service
from squafix.permissions import ApprovalService, ApprovalStore
from squafix.web import mount_dashboard
from squafix.workspace.registry import WorkspaceRegistry

logger = get_logger(__name__)


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    env: str
    auth_required: bool  # the dashboard asks for the API token when True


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
    audit = AuditLogger(settings.audit_log_path)
    app.state.approvals = ApprovalService(
        store=ApprovalStore(settings.approvals_db_path),
        audit=audit,
        ttl=timedelta(minutes=settings.approval_ttl_minutes),
    )
    app.state.llm = build_llm_service(settings, audit)
    register_error_handlers(app)
    app.include_router(workspaces_router)
    app.include_router(approvals_router)
    app.include_router(changes_router)
    app.include_router(assistant_router)
    app.include_router(agents_router)
    app.include_router(reports_router)
    # Auth is registered before the dashboard's security-headers middleware, so that
    # middleware wraps it and 401 responses carry the same headers.
    install_auth(app, settings.api_token, audit)
    mount_dashboard(app)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            app=settings.app_name,
            version=__version__,
            env=settings.env,
            auth_required=settings.api_token is not None,
        )

    logger.info(
        "SQUAFIX app created (env=%s, approved workspaces=%d, llm=%s, auth=%s)",
        settings.env,
        len(app.state.registry.list()),
        app.state.llm.provider.name,
        "token" if settings.api_token else "off",
    )
    return app


app = create_app()

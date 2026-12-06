"""API token authentication: one shared bearer token, checked on every non-public request.

Public paths hold no repository data: the liveness check, the static dashboard files
(the page itself asks for the token) and the API schema/docs.
"""

import hmac

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import SecretStr

from squafix.core.audit import AuditLogger
from squafix.core.logging import get_logger

logger = get_logger(__name__)

PUBLIC_PATHS = frozenset({"/", "/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json", "/ui"})
PUBLIC_PREFIXES = ("/ui/",)


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def token_matches(header: str | None, token: SecretStr) -> bool:
    """Constant-time check of an 'Authorization: Bearer <token>' header."""
    if not header:
        return False
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value:
        return False
    return hmac.compare_digest(value.strip().encode(), token.get_secret_value().encode())


def install_auth(app: FastAPI, token: SecretStr | None, audit: AuditLogger) -> None:
    """Require the token on every non-public route. No token = open (local development only)."""
    if token is None:
        logger.warning("SQUAFIX_API_TOKEN is not set: the API is open to anyone who can reach it; "
                       "bind to 127.0.0.1 only")
        return

    @app.middleware("http")
    async def require_token(request: Request, call_next) -> Response:
        if request.method == "OPTIONS" or is_public(request.url.path):
            return await call_next(request)
        if not token_matches(request.headers.get("authorization"), token):
            # Record the path only — never the presented token.
            audit.record("api.auth", request.url.path, "denied", "missing or invalid API token")
            return JSONResponse(
                status_code=401,
                content={"error": "AuthenticationError", "detail": "missing or invalid API token"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)

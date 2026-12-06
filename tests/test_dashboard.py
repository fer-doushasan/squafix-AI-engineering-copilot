"""Dashboard tests: served correctly, strict security headers, and XSS-safe JS."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.core.config import Settings
from squafix.main import create_app
from squafix.web import STATIC_DIR


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    settings = Settings(_env_file=None, audit_log_path=tmp_path / "a.jsonl", approvals_db_path=tmp_path / "a.db")
    return TestClient(create_app(settings))


def test_root_redirects_to_ui(client: TestClient):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/ui/"


@pytest.mark.parametrize(
    ("path", "content_type"),
    [("/ui/", "text/html"), ("/ui/app.js", "javascript"), ("/ui/style.css", "text/css")],
)
def test_static_files_served(client: TestClient, path: str, content_type: str):
    response = client.get(path)
    assert response.status_code == 200
    assert content_type in response.headers["content-type"]


def test_unknown_static_file_404(client: TestClient):
    assert client.get("/ui/nope.js").status_code == 404


@pytest.mark.parametrize("path", ["/ui/../src/squafix/main.py", "/ui/%2e%2e/%2e%2e/pyproject.toml"])
def test_static_traversal_blocked(client: TestClient, path: str):
    response = client.get(path)
    assert response.status_code == 404 or "[project]" not in response.text


@pytest.mark.parametrize("path", ["/ui/", "/health", "/workspaces"])
def test_security_headers_everywhere(client: TestClient, path: str):
    headers = client.get(path).headers
    csp = headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"


# ---------- static analysis of the front-end ----------

APP_JS = (STATIC_DIR / "app.js").read_text()
INDEX_HTML = (STATIC_DIR / "index.html").read_text()


@pytest.mark.parametrize(
    "pattern",
    ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setTimeout(\""],
)
def test_js_has_no_html_injection_sinks(pattern: str):
    """Repository data is untrusted: the UI must never turn strings into HTML or code."""
    assert pattern not in APP_JS


def test_html_has_no_inline_script_or_handlers():
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", INDEX_HTML), "inline <script> blocks are not allowed"
    assert not re.search(r"\son[a-z]+=", INDEX_HTML), "inline event handlers are not allowed"


def test_html_references_existing_assets():
    for asset in re.findall(r'(?:src|href)="([^"]+)"', INDEX_HTML):
        path = asset.split("?", 1)[0]  # "?v=3" is a cache-busting version, not part of the file name
        assert (STATIC_DIR / path).is_file(), asset


def test_js_calls_only_existing_api_routes(client: TestClient):
    """Every fixed API prefix used in app.js must exist in the OpenAPI schema."""
    routes = set(client.app.openapi()["paths"])
    used = set(re.findall(r'"(/(?:health|llm/status|workspaces|approvals))', APP_JS))
    for prefix in used:
        assert any(route.startswith(prefix) for route in routes), prefix


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_js_syntax_is_valid():
    result = subprocess.run(["node", "--check", str(STATIC_DIR / "app.js")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

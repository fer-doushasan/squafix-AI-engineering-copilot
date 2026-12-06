"""API token authentication tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from squafix.core.auth import is_public, token_matches
from squafix.core.config import Settings
from squafix.main import create_app

TOKEN = "s3cret-token-for-tests-0123456789"


def make_settings(tmp_path: Path, sample_repo: Path, **kw) -> Settings:
    return Settings(_env_file=None, workspace_roots=[sample_repo],
                    audit_log_path=tmp_path / "logs" / "a.jsonl", approvals_db_path=tmp_path / "data" / "a.db", **kw)


# ---------- helpers ----------


@pytest.mark.parametrize("header,ok", [
    (f"Bearer {TOKEN}", True),
    (f"bearer {TOKEN}", True),
    (f"Bearer  {TOKEN} ", True),
    (None, False),
    ("", False),
    ("Bearer", False),
    ("Bearer wrong-token", False),
    (f"Basic {TOKEN}", False),
    (TOKEN, False),
    (f"Bearer {TOKEN}x", False),
])
def test_token_matches(header, ok):
    assert token_matches(header, SecretStr(TOKEN)) is ok


@pytest.mark.parametrize("path,public", [
    ("/health", True), ("/", True), ("/ui", True), ("/ui/", True), ("/ui/app.js", True),
    ("/docs", True), ("/openapi.json", True),
    ("/workspaces", False), ("/approvals", False), ("/uiadmin", False), ("/healthz", False), ("/llm/status", False),
])
def test_is_public(path, public):
    assert is_public(path) is public


# ---------- settings ----------


def test_settings_token_rules(tmp_path, sample_repo):
    assert make_settings(tmp_path, sample_repo, api_token="   ").api_token is None  # blank = unset
    with pytest.raises(ValidationError, match="at least 16"):
        make_settings(tmp_path, sample_repo, api_token="short")
    with pytest.raises(ValidationError, match="required when SQUAFIX_ENV=production"):
        make_settings(tmp_path, sample_repo, env="production")
    assert make_settings(tmp_path, sample_repo, env="production", api_token=TOKEN).api_token is not None


def test_token_is_not_printed(tmp_path, sample_repo):
    settings = make_settings(tmp_path, sample_repo, api_token=TOKEN)
    assert TOKEN not in repr(settings) and TOKEN not in str(settings.model_dump())


# ---------- API ----------


@pytest.fixture
def secured(tmp_path, sample_repo):
    app = create_app(make_settings(tmp_path, sample_repo, api_token=TOKEN))
    return TestClient(app), sample_repo.name, tmp_path


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_public_paths_need_no_token(secured):
    c, _, _ = secured
    health = c.get("/health")
    assert health.status_code == 200 and health.json()["auth_required"] is True
    assert c.get("/ui/").status_code == 200
    assert c.get("/ui/app.js").status_code == 200
    assert c.get("/openapi.json").status_code == 200


def test_api_requires_token(secured):
    c, ws, _ = secured
    for method, path in [("GET", "/workspaces"), ("GET", f"/workspaces/{ws}/files"), ("GET", "/approvals"),
                         ("GET", "/llm/status"), ("POST", "/approvals")]:
        r = c.request(method, path)
        assert r.status_code == 401, (method, path)
        assert r.json() == {"error": "AuthenticationError", "detail": "missing or invalid API token"}
        assert r.headers["www-authenticate"] == "Bearer"
        assert r.headers["x-frame-options"] == "DENY"  # security headers still applied
    assert c.get("/workspaces", headers=auth("wrong-token-value-123")).status_code == 401


def test_valid_token_is_accepted(secured):
    c, ws, _ = secured
    r = c.get("/workspaces", headers=auth())
    assert r.status_code == 200 and r.json()[0]["id"] == ws
    assert c.get(f"/workspaces/{ws}/file", params={"path": "src/app.py"}, headers=auth()).status_code == 200
    assert c.get(f"/workspaces/{ws}/file", params={"path": ".env"}, headers=auth()).status_code == 403


def test_unknown_paths_are_401_not_404(secured):
    c, _, _ = secured
    assert c.get("/does-not-exist").status_code == 401  # no route discovery without a token


def test_denials_are_audited_without_the_token(secured):
    c, _, tmp_path = secured
    c.get("/workspaces", headers=auth("attacker-guess-0123456789"))
    log = (tmp_path / "logs" / "a.jsonl").read_text()
    assert '"api.auth"' in log and '"/workspaces"' in log
    assert "attacker-guess" not in log and TOKEN not in log


def test_no_token_configured_keeps_api_open(tmp_path, sample_repo):
    c = TestClient(create_app(make_settings(tmp_path, sample_repo)))
    assert c.get("/health").json()["auth_required"] is False
    assert c.get("/workspaces").status_code == 200

"""API tests: the HTTP layer must keep every M1 safety rule."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.core.config import Settings
from squafix.main import create_app


@pytest.fixture
def client(sample_repo: Path, tmp_path: Path) -> TestClient:
    settings = Settings(
        _env_file=None,
        workspace_roots=[sample_repo],
        max_file_bytes=1_000,
        audit_log_path=tmp_path / "logs" / "audit.jsonl",
    )
    return TestClient(create_app(settings))


# ---------- listing workspaces ----------


def test_lists_approved_workspaces(client: TestClient, sample_repo: Path):
    response = client.get("/workspaces")
    assert response.status_code == 200
    assert response.json() == [{"id": "repo", "root": str(sample_repo), "available": True}]


def test_no_workspaces_when_none_approved(tmp_path: Path):
    settings = Settings(_env_file=None, audit_log_path=tmp_path / "a.jsonl")
    assert TestClient(create_app(settings)).get("/workspaces").json() == []


def test_duplicate_folder_names_get_unique_ids(tmp_path: Path):
    a, b = tmp_path / "a" / "app", tmp_path / "b" / "app"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    settings = Settings(_env_file=None, workspace_roots=[a, b, a], audit_log_path=tmp_path / "x.jsonl")
    ids = [w["id"] for w in TestClient(create_app(settings)).get("/workspaces").json()]
    assert ids == ["app", "app-2"]


def test_unknown_workspace_id_is_404(client: TestClient):
    response = client.get("/workspaces/not-approved/file", params={"path": "README.md"})
    assert response.status_code == 404
    assert response.json()["error"] == "PathNotFoundError"


# ---------- reading files ----------


def test_read_file(client: TestClient):
    response = client.get("/workspaces/repo/file", params={"path": "src/app.py"})
    assert response.status_code == 200
    body = response.json()
    assert body["path"] == "src/app.py"
    assert body["line_count"] == 2


def test_file_path_is_required(client: TestClient):
    assert client.get("/workspaces/repo/file").status_code == 422


@pytest.mark.parametrize(
    ("path", "status", "error"),
    [
        (".env", 403, "AccessDeniedError"),
        ("../outside/passwords.txt", 403, "AccessDeniedError"),
        ("/etc/passwd", 403, "AccessDeniedError"),
        (".git/config", 403, "AccessDeniedError"),
        ("missing.py", 404, "PathNotFoundError"),
        ("logo.png", 415, "NotTextFileError"),
        ("src", 400, "WorkspaceError"),
    ],
)
def test_read_file_errors(client: TestClient, outside_file: Path, path: str, status: int, error: str):
    response = client.get("/workspaces/repo/file", params={"path": path})
    assert response.status_code == status
    assert response.json()["error"] == error


def test_too_large_file_is_413(client: TestClient, sample_repo: Path):
    (sample_repo / "big.txt").write_text("x" * 1_001)
    response = client.get("/workspaces/repo/file", params={"path": "big.txt"})
    assert response.status_code == 413


def test_error_response_never_leaks_secret_content(client: TestClient):
    response = client.get("/workspaces/repo/file", params={"path": ".env"})
    assert "super-secret-value" not in response.text


# ---------- listing files ----------


def test_list_files_root(client: TestClient):
    response = client.get("/workspaces/repo/files")
    assert response.status_code == 200
    names = [e["name"] for e in response.json()]
    assert ".env" not in names and ".git" not in names
    assert "README.md" in names


def test_list_files_subfolder(client: TestClient):
    response = client.get("/workspaces/repo/files", params={"path": "src"})
    assert [e["path"] for e in response.json()] == ["src/app.py"]


def test_list_files_outside_is_403(client: TestClient):
    assert client.get("/workspaces/repo/files", params={"path": ".."}).status_code == 403


# ---------- read-only guarantee ----------


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_no_write_methods(client: TestClient, method: str):
    response = getattr(client, method)("/workspaces/repo/file", params={"path": "README.md"})
    assert response.status_code == 405


# ---------- summary ----------


def test_summary_endpoint(client: TestClient):
    response = client.get("/workspaces/repo/summary")
    assert response.status_code == 200
    body = response.json()
    assert body["workspace_id"] == "repo"
    assert body["total_files"] == 4  # app.py, README.md, .env.example, logo.png
    assert body["truncated"] is False


def test_audit_log_written_through_api(client: TestClient, tmp_path: Path):
    client.get("/workspaces/repo/file", params={"path": ".env"})
    log = (tmp_path / "logs" / "audit.jsonl").read_text()
    assert '"target":".env"' in log
    assert '"outcome":"denied"' in log

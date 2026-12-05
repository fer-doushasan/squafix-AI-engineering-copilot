"""End-to-end API tests: propose -> approve -> diff -> apply."""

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
        approvals_db_path=tmp_path / "data" / "approvals.db",
        backup_dir=tmp_path / "data" / "backups",
    )
    return TestClient(create_app(settings))


def propose(client: TestClient, path: str = "src/app.py", content: str = "print('v2')\n") -> dict:
    response = client.post(
        "/workspaces/repo/changes",
        json={"path": path, "content": content, "summary": "update", "requested_by": "dev-agent"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_full_flow(client: TestClient, sample_repo: Path):
    proposal = propose(client)
    approval_id = proposal["approval"]["id"]
    assert "+print('v2')" in proposal["diff"]
    assert proposal["approval"]["status"] == "pending"

    diff = client.get(f"/approvals/{approval_id}/diff")
    assert diff.status_code == 200
    assert diff.json()["path"] == "src/app.py"

    assert client.post(f"/approvals/{approval_id}/approve").status_code == 200

    applied = client.post(f"/approvals/{approval_id}/apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] is False
    assert (sample_repo / "src" / "app.py").read_text() == "print('v2')\n"

    again = client.post(f"/approvals/{approval_id}/apply")
    assert again.status_code == 409


def test_apply_pending_is_409_and_file_unchanged(client: TestClient, sample_repo: Path):
    approval_id = propose(client, content="HACKED\n")["approval"]["id"]
    response = client.post(f"/approvals/{approval_id}/apply")
    assert response.status_code == 409
    assert "HACKED" not in (sample_repo / "src" / "app.py").read_text()


def test_stale_apply_is_409(client: TestClient, sample_repo: Path):
    approval_id = propose(client)["approval"]["id"]
    client.post(f"/approvals/{approval_id}/approve")
    (sample_repo / "src" / "app.py").write_text("changed by human\n")

    response = client.post(f"/approvals/{approval_id}/apply")
    assert response.status_code == 409
    assert response.json()["error"] == "StaleFileError"


@pytest.mark.parametrize(
    ("path", "status"),
    [(".env", 403), (".git/config", 403), ("../evil.txt", 403), ("missing_dir/a.py", 404), ("logo.png", 415)],
)
def test_propose_refusals(client: TestClient, path: str, status: int):
    response = client.post(
        "/workspaces/repo/changes", json={"path": path, "content": "x\n", "summary": "s"}
    )
    assert response.status_code == status


def test_propose_too_large_is_413(client: TestClient):
    response = client.post(
        "/workspaces/repo/changes", json={"path": "big.txt", "content": "x" * 1_001, "summary": "s"}
    )
    assert response.status_code == 413


def test_propose_unknown_workspace_is_404(client: TestClient):
    response = client.post("/workspaces/nope/changes", json={"path": "a.py", "content": "x", "summary": "s"})
    assert response.status_code == 404


def test_apply_non_file_write_is_400(client: TestClient):
    created = client.post(
        "/approvals",
        json={"action": {"kind": "command.run", "level": "execute", "workspace_id": "repo",
                         "target": "pytest", "summary": "run"}},
    ).json()
    client.post(f"/approvals/{created['id']}/approve")
    response = client.post(f"/approvals/{created['id']}/apply")
    assert response.status_code == 400
    assert response.json()["error"] == "UnsupportedActionError"


def test_apply_unknown_id_is_404(client: TestClient):
    assert client.post(f"/approvals/{'0' * 32}/apply").status_code == 404

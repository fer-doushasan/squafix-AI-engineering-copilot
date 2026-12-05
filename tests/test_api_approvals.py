"""API tests for /approvals."""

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
        audit_log_path=tmp_path / "logs" / "audit.jsonl",
        approvals_db_path=tmp_path / "data" / "approvals.db",
    )
    return TestClient(create_app(settings))


def action(**overrides) -> dict:
    body = {
        "kind": "file.write",
        "level": "write",
        "workspace_id": "repo",
        "target": "src/app.py",
        "summary": "Update greeting",
        "payload": {"content": "print('v2')\n"},
    }
    body.update(overrides)
    return {"action": body, "requested_by": "dev-agent"}


def create(client: TestClient, **overrides) -> dict:
    response = client.post("/approvals", json=action(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


# ---------- create ----------


def test_create_returns_pending(client: TestClient):
    body = create(client)
    assert body["status"] == "pending"
    assert len(body["id"]) == 32
    assert body["action"]["target"] == "src/app.py"


def test_create_for_unknown_workspace_is_404(client: TestClient):
    response = client.post("/approvals", json=action(workspace_id="nope"))
    assert response.status_code == 404


def test_create_read_action_is_400(client: TestClient):
    response = client.post("/approvals", json=action(level="read"))
    assert response.status_code == 400
    assert response.json()["error"] == "ApprovalNotRequiredError"


@pytest.mark.parametrize(
    "overrides",
    [{"kind": "rm -rf"}, {"level": "admin"}, {"summary": ""}, {"extra_field": 1}],
)
def test_create_validation_errors_are_422(client: TestClient, overrides: dict):
    assert client.post("/approvals", json=action(**overrides)).status_code == 422


# ---------- decide ----------


def test_approve_then_approve_again_is_409(client: TestClient):
    approval_id = create(client)["id"]

    first = client.post(f"/approvals/{approval_id}/approve", json={"note": "ok"})
    assert first.status_code == 200
    assert first.json()["status"] == "approved"
    assert first.json()["decision_note"] == "ok"

    second = client.post(f"/approvals/{approval_id}/approve")
    assert second.status_code == 409


def test_reject_without_body(client: TestClient):
    approval_id = create(client)["id"]
    response = client.post(f"/approvals/{approval_id}/reject")
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"


def test_note_too_long_is_422(client: TestClient):
    approval_id = create(client)["id"]
    response = client.post(f"/approvals/{approval_id}/approve", json={"note": "x" * 501})
    assert response.status_code == 422


# ---------- read ----------


def test_get_unknown_id_is_404(client: TestClient):
    assert client.get(f"/approvals/{'0' * 32}").status_code == 404


@pytest.mark.parametrize("bad_id", ["abc", "../../etc", "Z" * 32])
def test_malformed_id_is_422(client: TestClient, bad_id: str):
    assert client.get(f"/approvals/{bad_id}").status_code in (404, 422)


def test_list_filter_pending(client: TestClient):
    pending_id = create(client, target="a.py")["id"]
    approved_id = create(client, target="b.py")["id"]
    client.post(f"/approvals/{approved_id}/approve")

    pending = client.get("/approvals", params={"status": "pending"}).json()
    assert [r["id"] for r in pending] == [pending_id]
    assert len(client.get("/approvals").json()) == 2


def test_invalid_status_filter_is_422(client: TestClient):
    assert client.get("/approvals", params={"status": "maybe"}).status_code == 422


# ---------- approving executes nothing ----------


def test_approving_does_not_change_any_file(client: TestClient, sample_repo: Path):
    before = (sample_repo / "src" / "app.py").read_text()
    approval_id = create(client, payload={"content": "HACKED\n"})["id"]
    client.post(f"/approvals/{approval_id}/approve")
    assert (sample_repo / "src" / "app.py").read_text() == before

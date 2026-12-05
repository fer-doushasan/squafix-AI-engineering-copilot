"""Unit tests for the approval workflow (service + SQLite store)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from squafix.core.audit import AuditLogger
from squafix.permissions import (
    ActionMismatchError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalNotRequiredError,
    ApprovalRequiredError,
    ApprovalService,
    ApprovalStateError,
    ApprovalStatus,
    ApprovalStore,
    PermissionLevel,
    ProposedAction,
)


class FakeClock:
    """A clock we can move forward manually — no real waiting in tests."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "approvals.db"


@pytest.fixture
def service(db_path: Path, audit: AuditLogger, clock: FakeClock) -> ApprovalService:
    return ApprovalService(ApprovalStore(db_path), audit, ttl=timedelta(minutes=30), clock=clock)


def write_action(content: str = "print('v2')\n") -> ProposedAction:
    return ProposedAction(
        kind="file.write",
        level=PermissionLevel.WRITE,
        workspace_id="repo",
        target="src/app.py",
        summary="Update greeting",
        payload={"content": content},
    )


READ_ACTION = ProposedAction(
    kind="file.read", level=PermissionLevel.READ, workspace_id="repo", target="README.md", summary="Read docs"
)


# ---------- happy path ----------


def test_full_lifecycle(service: ApprovalService):
    req = service.request(write_action(), requested_by="dev-agent")
    assert req.status is ApprovalStatus.PENDING

    approved = service.approve(req.id, note="looks good")
    assert approved.status is ApprovalStatus.APPROVED
    assert approved.decision_note == "looks good"

    consumed = service.authorize(write_action(), req.id)
    assert consumed is not None and consumed.status is ApprovalStatus.CONSUMED
    assert service.get(req.id).status is ApprovalStatus.CONSUMED


def test_read_actions_never_need_approval(service: ApprovalService):
    assert service.authorize(READ_ACTION, approval_id=None) is None
    with pytest.raises(ApprovalNotRequiredError):
        service.request(READ_ACTION, requested_by="x")


# ---------- the gate refuses ----------


def test_write_without_approval_id_is_refused(service: ApprovalService):
    with pytest.raises(ApprovalRequiredError):
        service.authorize(write_action(), approval_id=None)


def test_pending_approval_cannot_be_used(service: ApprovalService):
    req = service.request(write_action(), "agent")
    with pytest.raises(ApprovalStateError, match="pending"):
        service.authorize(write_action(), req.id)


def test_rejected_approval_cannot_be_used(service: ApprovalService):
    req = service.request(write_action(), "agent")
    service.reject(req.id, note="no")
    with pytest.raises(ApprovalStateError, match="rejected"):
        service.authorize(write_action(), req.id)


def test_approval_is_single_use(service: ApprovalService):
    req = service.request(write_action(), "agent")
    service.approve(req.id)
    service.authorize(write_action(), req.id)
    with pytest.raises(ApprovalStateError, match="consumed"):
        service.authorize(write_action(), req.id)


def test_changed_action_is_refused(service: ApprovalService):
    """Approve content A, then try to write content B with the same id."""
    req = service.request(write_action("safe change\n"), "agent")
    service.approve(req.id)
    with pytest.raises(ActionMismatchError):
        service.authorize(write_action("rm -rf /\n"), req.id)
    # A refused attempt must NOT burn the approval.
    assert service.get(req.id).status is ApprovalStatus.APPROVED


def test_unknown_id(service: ApprovalService):
    with pytest.raises(ApprovalNotFoundError):
        service.authorize(write_action(), "0" * 32)


# ---------- decisions ----------


def test_cannot_decide_twice(service: ApprovalService):
    req = service.request(write_action(), "agent")
    service.approve(req.id)
    with pytest.raises(ApprovalStateError):
        service.approve(req.id)
    with pytest.raises(ApprovalStateError):
        service.reject(req.id)


# ---------- expiry ----------


def test_pending_request_expires(service: ApprovalService, clock: FakeClock):
    req = service.request(write_action(), "agent")
    clock.advance(minutes=31)
    assert service.get(req.id).status is ApprovalStatus.EXPIRED
    with pytest.raises(ApprovalStateError, match="expired"):
        service.approve(req.id)


def test_approved_but_unused_expires(service: ApprovalService, clock: FakeClock):
    req = service.request(write_action(), "agent")
    service.approve(req.id)
    clock.advance(minutes=31)
    with pytest.raises(ApprovalExpiredError):
        service.authorize(write_action(), req.id)


def test_not_expired_just_before_ttl(service: ApprovalService, clock: FakeClock):
    req = service.request(write_action(), "agent")
    clock.advance(minutes=29)
    assert service.get(req.id).status is ApprovalStatus.PENDING


# ---------- fingerprint, persistence, listing, audit ----------


def test_fingerprint_ignores_key_order_but_not_values():
    a = write_action().model_copy(update={"payload": {"x": 1, "y": 2}})
    b = write_action().model_copy(update={"payload": {"y": 2, "x": 1}})
    c = write_action().model_copy(update={"payload": {"x": 1, "y": 3}})
    assert a.fingerprint() == b.fingerprint()
    assert a.fingerprint() != c.fingerprint()


def test_requests_survive_restart(db_path: Path, audit: AuditLogger, clock: FakeClock):
    first = ApprovalService(ApprovalStore(db_path), audit, clock=clock)
    req = first.request(write_action(), "agent")

    restarted = ApprovalService(ApprovalStore(db_path), audit, clock=clock)
    assert restarted.get(req.id).status is ApprovalStatus.PENDING


def test_list_filters_by_status(service: ApprovalService, clock: FakeClock):
    a = service.request(write_action("a"), "agent")
    clock.advance(seconds=1)
    b = service.request(write_action("b"), "agent")
    service.approve(b.id)

    assert [r.id for r in service.list()] == [b.id, a.id]  # newest first
    assert [r.id for r in service.list(status=ApprovalStatus.PENDING)] == [a.id]


def test_every_step_is_audited(service: ApprovalService, audit: AuditLogger):
    req = service.request(write_action(), "agent")
    service.approve(req.id)
    service.authorize(write_action(), req.id)
    with pytest.raises(ApprovalStateError):
        service.authorize(write_action(), req.id)

    assert [(e.action, e.outcome) for e in audit.read_events()] == [
        ("approval.request", "pending"),
        ("approval.approve", "allowed"),
        ("approval.consume", "allowed"),
        ("approval.consume", "denied"),
    ]


def test_audit_does_not_contain_payload(service: ApprovalService, audit: AuditLogger):
    service.request(write_action("TOP-SECRET-CONTENT"), "agent")
    assert "TOP-SECRET-CONTENT" not in audit.log_path.read_text()


@pytest.mark.parametrize("bad_kind", ["write", "File.Write", "file.write;rm", "", "file."])
def test_invalid_action_kind_rejected(bad_kind: str):
    with pytest.raises(ValueError):
        ProposedAction(kind=bad_kind, level="write", workspace_id="r", target="t", summary="s")


def test_oversized_payload_rejected():
    with pytest.raises(ValueError, match="payload larger"):
        write_action("x" * 200_000)

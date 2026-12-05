"""ApprovalService: the single gate every WRITE/EXECUTE action must pass.

Lifecycle:  pending -> approved -> consumed
                    -> rejected
            pending/approved -> expired (after TTL)
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from squafix.core.audit import AuditLogger, Outcome
from squafix.permissions.errors import (
    ActionMismatchError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalNotRequiredError,
    ApprovalRequiredError,
    ApprovalStateError,
)
from squafix.permissions.models import (
    ApprovalRequest,
    ApprovalStatus,
    PermissionLevel,
    ProposedAction,
)
from squafix.permissions.store import ApprovalStore

Clock = Callable[[], datetime]
ACTIVE = (ApprovalStatus.PENDING, ApprovalStatus.APPROVED)


def utc_now() -> datetime:
    return datetime.now(UTC)


class ApprovalService:
    def __init__(
        self,
        store: ApprovalStore,
        audit: AuditLogger,
        ttl: timedelta = timedelta(minutes=30),
        clock: Clock = utc_now,
    ) -> None:
        self.store = store
        self.audit = audit
        self.ttl = ttl
        self.clock = clock  # injectable so tests can "move time forward"

    # --- creating & reading ----------------------------------------------

    def request(self, action: ProposedAction, requested_by: str) -> ApprovalRequest:
        """Record a proposed WRITE/EXECUTE action. Nothing is executed."""
        if action.level is PermissionLevel.READ:
            raise ApprovalNotRequiredError("read actions do not need approval")
        now = self.clock()
        req = ApprovalRequest(
            id=uuid4().hex,  # random 128-bit id: cannot be guessed
            action=action,
            fingerprint=action.fingerprint(),
            status=ApprovalStatus.PENDING,
            requested_by=requested_by,
            created_at=now,
            expires_at=now + self.ttl,
        )
        self.store.add(req)
        self._audit("approval.request", req, "pending", f"by {requested_by}")
        return req

    def get(self, approval_id: str) -> ApprovalRequest:
        req = self.store.get(approval_id)
        if req is None:
            raise ApprovalNotFoundError(f"approval not found: {approval_id}")
        return self._expire_if_due(req)

    def list(self, status: ApprovalStatus | None = None, limit: int = 100) -> list[ApprovalRequest]:
        requests = [self._expire_if_due(r) for r in self.store.list(limit)]
        return [r for r in requests if status is None or r.status is status]

    # --- user decisions ------------------------------------------------

    def approve(self, approval_id: str, note: str | None = None) -> ApprovalRequest:
        return self._decide(approval_id, ApprovalStatus.APPROVED, note)

    def reject(self, approval_id: str, note: str | None = None) -> ApprovalRequest:
        return self._decide(approval_id, ApprovalStatus.REJECTED, note)

    # --- the gate used by executors (file writer, command runner, ...) ---

    def authorize(self, action: ProposedAction, approval_id: str | None) -> ApprovalRequest | None:
        """Call this right before performing `action`.

        READ  -> always allowed, returns None.
        WRITE/EXECUTE -> needs an approved, unexpired, unused approval for
        exactly this action; the approval is consumed (single use).
        """
        if action.level is PermissionLevel.READ:
            return None
        if not approval_id:
            raise ApprovalRequiredError(f"'{action.kind}' requires approval")
        return self._consume(approval_id, action)

    # --- internals -------------------------------------------------------

    def _decide(self, approval_id: str, new_status: ApprovalStatus, note: str | None) -> ApprovalRequest:
        req = self.get(approval_id)
        if req.status is not ApprovalStatus.PENDING:
            raise ApprovalStateError(f"cannot {_verb(new_status)}: status is '{req.status}'")
        updated = req.model_copy(
            update={"status": new_status, "decided_at": self.clock(), "decision_note": note}
        )
        if not self.store.transition(ApprovalStatus.PENDING, updated):
            raise ApprovalStateError("approval changed at the same time; reload and retry")
        outcome: Outcome = "allowed" if new_status is ApprovalStatus.APPROVED else "denied"
        self._audit(f"approval.{_verb(new_status)}", updated, outcome, note)
        return updated

    def check(self, action: ProposedAction, approval_id: str) -> ApprovalRequest:
        """Verify the approval could be used for `action`, WITHOUT consuming it.

        Executors call this first, do their own pre-checks (e.g. stale file),
        and only then call authorize().
        """
        req = self.get(approval_id)
        try:
            if req.status is ApprovalStatus.EXPIRED:
                raise ApprovalExpiredError(f"approval expired: {approval_id}")
            if req.status is not ApprovalStatus.APPROVED:
                raise ApprovalStateError(f"cannot use approval: status is '{req.status}'")
            if action.fingerprint() != req.fingerprint:
                raise ActionMismatchError("action differs from what was approved")
        except (ApprovalExpiredError, ApprovalStateError, ActionMismatchError) as exc:
            self._audit("approval.consume", req, "denied", str(exc))
            raise
        return req

    def _consume(self, approval_id: str, action: ProposedAction) -> ApprovalRequest:
        req = self.check(action, approval_id)

        updated = req.model_copy(update={"status": ApprovalStatus.CONSUMED, "consumed_at": self.clock()})
        if not self.store.transition(ApprovalStatus.APPROVED, updated):
            self._audit("approval.consume", req, "denied", "already used")
            raise ApprovalStateError("approval was already used")
        self._audit("approval.consume", updated, "allowed")
        return updated

    def _expire_if_due(self, req: ApprovalRequest) -> ApprovalRequest:
        if req.status not in ACTIVE or self.clock() < req.expires_at:
            return req
        expired = req.model_copy(update={"status": ApprovalStatus.EXPIRED})
        if self.store.transition(req.status, expired):
            self._audit("approval.expire", expired, "denied", "ttl elapsed")
            return expired
        return self.store.get(req.id) or expired  # someone else changed it first

    def _audit(self, action: str, req: ApprovalRequest, outcome: Outcome, reason: str | None = None) -> None:
        detail = f"{req.action.kind} {req.action.workspace_id}:{req.action.target}"
        self.audit.record(action, req.id, outcome, f"{detail} | {reason}" if reason else detail)


def _verb(status: ApprovalStatus) -> str:
    return "approve" if status is ApprovalStatus.APPROVED else "reject"

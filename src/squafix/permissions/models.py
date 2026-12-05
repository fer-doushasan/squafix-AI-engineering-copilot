"""Data models for permission levels and approval requests."""

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_PAYLOAD_BYTES = 100_000


class PermissionLevel(StrEnum):
    READ = "read"  # never changes anything — no approval needed
    WRITE = "write"  # changes files — approval required
    EXECUTE = "execute"  # runs commands / changes system state — approval required


class ApprovalStatus(StrEnum):
    PENDING = "pending"  # waiting for the user
    APPROVED = "approved"  # user said yes; can be used exactly once
    REJECTED = "rejected"  # user said no (final)
    EXPIRED = "expired"  # not decided/used in time (final)
    CONSUMED = "consumed"  # approval was used to run the action (final)


class ProposedAction(BaseModel):
    """Exactly what an agent wants to do. This is what the user approves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(
        pattern=r"^[a-z][a-z_]*\.[a-z][a-z_]*$",
        max_length=64,
        examples=["file.write", "command.run"],
    )
    level: PermissionLevel
    workspace_id: str = Field(min_length=1, max_length=100)
    target: str = Field(min_length=1, max_length=1024, examples=["src/app.py"])
    summary: str = Field(min_length=1, max_length=500, description="Human-readable explanation")
    payload: dict[str, Any] = Field(default_factory=dict, description="Exact details, e.g. new content")

    @field_validator("payload")
    @classmethod
    def _payload_not_too_big(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value, default=str)) > MAX_PAYLOAD_BYTES:
            raise ValueError(f"payload larger than {MAX_PAYLOAD_BYTES} bytes")
        return value

    def fingerprint(self) -> str:
        """SHA-256 of the canonical JSON form.

        Same action -> same fingerprint, regardless of dict key order.
        Any change (even one character of payload) -> different fingerprint.
        """
        canonical = json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ApprovalRequest(BaseModel):
    id: str
    action: ProposedAction
    fingerprint: str
    status: ApprovalStatus
    requested_by: str
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None = None
    decision_note: str | None = None
    consumed_at: datetime | None = None

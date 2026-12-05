"""Append-only audit log (JSON Lines) for every tool / workspace action.

Rule: the audit log records *what was attempted and the outcome* —
never file contents or secrets.
"""

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from squafix.core.logging import get_logger

logger = get_logger(__name__)

Outcome = Literal["allowed", "denied", "error", "pending"]


class AuditEvent(BaseModel):
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    action: str  # e.g. "workspace.read_file"
    target: str  # the path/resource the action was aimed at (as requested)
    outcome: Outcome
    reason: str | None = None


class AuditLogger:
    """Writes one JSON object per line to the audit file."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self._lock = threading.Lock()

    def record(
        self, action: str, target: str, outcome: Outcome, reason: str | None = None
    ) -> AuditEvent:
        event = AuditEvent(action=action, target=target, outcome=outcome, reason=reason)
        line = event.model_dump_json()
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        logger.info("audit %s %s -> %s", action, target, outcome)
        return event

    def read_events(self) -> list[AuditEvent]:
        """Load all events (handy for tests and a future dashboard)."""
        if not self.log_path.exists():
            return []
        with self.log_path.open(encoding="utf-8") as fh:
            return [AuditEvent(**json.loads(line)) for line in fh if line.strip()]

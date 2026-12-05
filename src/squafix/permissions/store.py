"""SQLite persistence for approval requests (Python standard library only)."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from squafix.permissions.models import ApprovalRequest, ApprovalStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    id         TEXT PRIMARY KEY,
    status     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    data       TEXT NOT NULL
)
"""


class ApprovalStore:
    """Stores each request as JSON, with `status` as a column for safe updates."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=5)
        try:
            with conn:  # commit on success, rollback on error
                yield conn
        finally:
            conn.close()

    def add(self, request: ApprovalRequest) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO approvals (id, status, created_at, data) VALUES (?, ?, ?, ?)",
                (request.id, request.status, request.created_at.isoformat(), request.model_dump_json()),
            )

    def get(self, approval_id: str) -> ApprovalRequest | None:
        with self._connect() as conn:
            row = conn.execute("SELECT data FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return ApprovalRequest.model_validate_json(row[0]) if row else None

    def list(self, limit: int = 100) -> list[ApprovalRequest]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT data FROM approvals ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [ApprovalRequest.model_validate_json(r[0]) for r in rows]

    def transition(self, expected: ApprovalStatus, updated: ApprovalRequest) -> bool:
        """Save `updated` only if the stored status is still `expected`.

        This "compare-and-set" makes double-approve / double-use impossible,
        even if two requests arrive at the same moment.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE approvals SET status = ?, data = ? WHERE id = ? AND status = ?",
                (updated.status, updated.model_dump_json(), updated.id, expected),
            )
        return cursor.rowcount == 1

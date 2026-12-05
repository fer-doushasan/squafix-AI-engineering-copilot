"""SQLite history of test-run reports (one row per approved run)."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from squafix.execution.test_runner import TestRunReport


class ReportSummary(BaseModel):
    approval_id: str
    workspace_id: str
    created_at: datetime
    status: str
    total: int
    passed: int
    failed: int
    errors: int
    duration_ms: int


class ReportStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS test_reports (
                    approval_id  TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    data         TEXT NOT NULL)"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_ws ON test_reports (workspace_id, created_at)")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=5)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def save(self, workspace_id: str, report: TestRunReport) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO test_reports (approval_id, workspace_id, created_at, data) VALUES (?, ?, ?, ?)",
                (report.approval_id, workspace_id, datetime.now(UTC).isoformat(), report.model_dump_json()),
            )

    def get(self, approval_id: str) -> tuple[str, TestRunReport] | None:
        """Returns (workspace_id, report) or None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT workspace_id, data FROM test_reports WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        return (row[0], TestRunReport.model_validate_json(row[1])) if row else None

    def list(self, workspace_id: str, limit: int = 20) -> list[ReportSummary]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT workspace_id, created_at, data FROM test_reports WHERE workspace_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (workspace_id, limit),
            ).fetchall()
        summaries = []
        for ws, created, data in rows:
            r = TestRunReport.model_validate_json(data)
            summaries.append(
                ReportSummary(
                    approval_id=r.approval_id, workspace_id=ws, created_at=datetime.fromisoformat(created),
                    status=r.status, total=r.total, passed=r.passed, failed=r.failed, errors=r.errors,
                    duration_ms=r.duration_ms,
                )
            )
        return summaries

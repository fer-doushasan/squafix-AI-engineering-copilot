"""LLMService: the single entry point for model calls (daily limit + audit)."""

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.llm.base import LLMProvider
from squafix.llm.claude_code import ClaudeCodeProvider
from squafix.llm.errors import LLMError, LLMQuotaError
from squafix.llm.mock import MockProvider
from squafix.llm.models import LLMRequest, LLMResponse

Today = Callable[[], date]


def utc_today() -> date:
    return datetime.now(UTC).date()


class DailyCallLimiter:
    """Counts LLM calls per UTC day in SQLite; refuses once the limit is hit."""

    def __init__(self, db_path: Path, limit: int, today: Today = utc_today) -> None:
        self.db_path = db_path
        self.limit = limit
        self.today = today
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS llm_usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL)")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=5)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def acquire(self) -> int:
        """Reserve one call for today. Returns the new count, or raises LLMQuotaError.

        The increment and the limit check are one SQL statement, so two
        concurrent requests can never both take the last slot.
        """
        day = self.today().isoformat()
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO llm_usage (day, calls) VALUES (?, 0)", (day,))
            cursor = conn.execute(
                "UPDATE llm_usage SET calls = calls + 1 WHERE day = ? AND calls < ?", (day, self.limit)
            )
            if cursor.rowcount != 1:
                raise LLMQuotaError(f"daily LLM call limit reached ({self.limit}); resets at 00:00 UTC")
            return conn.execute("SELECT calls FROM llm_usage WHERE day = ?", (day,)).fetchone()[0]

    def used_today(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT calls FROM llm_usage WHERE day = ?", (self.today().isoformat(),)).fetchone()
        return row[0] if row else 0


class LLMService:
    def __init__(self, provider: LLMProvider, audit: AuditLogger, limiter: DailyCallLimiter | None = None) -> None:
        self.provider = provider
        self.audit = audit
        self.limiter = limiter  # None = unlimited (only sensible for the mock)

    def complete(self, request: LLMRequest, purpose: str) -> LLMResponse:
        """Call the model. `purpose` is a short label for the audit log (e.g. 'ask:repo')."""
        target = f"{self.provider.name}:{purpose}"
        try:
            if self.limiter is not None:
                self.limiter.acquire()
            response = self.provider.complete(request)
        except LLMQuotaError as exc:
            self.audit.record("llm.complete", target, "denied", str(exc))
            raise
        except LLMError as exc:
            self.audit.record("llm.complete", target, "error", f"{type(exc).__name__}: {exc}")
            raise
        # Sizes and timing only — never prompt or answer text.
        self.audit.record(
            "llm.complete",
            target,
            "allowed",
            f"prompt_chars={len(request.prompt)} answer_chars={len(response.text)} ms={response.duration_ms}",
        )
        return response


def build_llm_service(settings: Settings, audit: AuditLogger) -> LLMService:
    if settings.llm_provider == "claude_code":
        provider: LLMProvider = ClaudeCodeProvider(
            binary=settings.claude_code_binary,
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
        )
        limiter = DailyCallLimiter(settings.approvals_db_path, settings.llm_daily_call_limit)
        return LLMService(provider, audit, limiter)
    return LLMService(MockProvider(), audit, limiter=None)

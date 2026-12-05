"""LLM layer tests. No real model is ever called: the CLI is replaced by a fake runner."""

import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.llm import (
    ClaudeCodeProvider,
    DailyCallLimiter,
    LLMQuotaError,
    LLMRequest,
    LLMResponseError,
    LLMService,
    LLMTimeoutError,
    LLMUnavailableError,
    MockProvider,
    build_llm_service,
)

REQUEST = LLMRequest(system="You are a test.", prompt="SECRET-PROMPT-TEXT\nWhat is 2+2?")


class FakeRunner:
    """Stands in for subprocess.run and records how it was called."""

    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "", raises: Exception | None = None):
        self.stdout, self.returncode, self.stderr, self.raises = stdout, returncode, stderr, raises
        self.calls: list[dict] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append({"cmd": cmd, **kwargs})
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


def ok_json(result: str = "4", **extra) -> str:
    return json.dumps({"type": "result", "is_error": False, "result": result, "total_cost_usd": 0.01, **extra})


# ---------- ClaudeCodeProvider: lockdown ----------


def test_main_model_is_the_one_with_most_output():
    usage = {"small-model": {"outputTokens": 5}, "big-model": {"outputTokens": 300}}
    response = ClaudeCodeProvider(runner=FakeRunner(ok_json(modelUsage=usage))).complete(REQUEST)
    assert response.model == "big-model"


def test_command_disables_every_tool():
    runner = FakeRunner(ok_json())
    ClaudeCodeProvider(runner=runner).complete(REQUEST)
    cmd = runner.calls[0]["cmd"]

    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--tools") + 1] == ""  # no built-in tools at all
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in cmd
    assert "bypassPermissions" not in cmd and "--dangerously-skip-permissions" not in cmd


def test_prompt_goes_via_stdin_not_argv():
    runner = FakeRunner(ok_json())
    ClaudeCodeProvider(runner=runner).complete(REQUEST)
    call = runner.calls[0]
    assert call["input"] == REQUEST.prompt
    assert not any("SECRET-PROMPT-TEXT" in part for part in call["cmd"])


def test_runs_in_empty_temp_dir(tmp_path: Path):
    runner = FakeRunner(ok_json())
    ClaudeCodeProvider(runner=runner).complete(REQUEST)
    cwd = Path(runner.calls[0]["cwd"])
    assert cwd.name.startswith("squafix-llm-")
    assert not cwd.exists()  # removed after the call


def test_api_key_is_not_passed_to_cli(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    runner = FakeRunner(ok_json())
    ClaudeCodeProvider(runner=runner).complete(REQUEST)
    assert "ANTHROPIC_API_KEY" not in runner.calls[0]["env"]


def test_model_flag_only_when_set():
    runner = FakeRunner(ok_json())
    ClaudeCodeProvider(runner=runner).complete(REQUEST)
    assert "--model" not in runner.calls[0]["cmd"]

    runner = FakeRunner(ok_json())
    ClaudeCodeProvider(model="sonnet", runner=runner).complete(REQUEST)
    cmd = runner.calls[0]["cmd"]
    assert cmd[cmd.index("--model") + 1] == "sonnet"


# ---------- ClaudeCodeProvider: responses ----------


def test_parses_successful_answer():
    response = ClaudeCodeProvider(runner=FakeRunner(ok_json("four", modelUsage={"claude-x": {}}))).complete(REQUEST)
    assert response.text == "four"
    assert response.provider == "claude_code"
    assert response.model == "claude-x"
    assert response.cost_usd == 0.01


def test_cli_missing_is_unavailable():
    provider = ClaudeCodeProvider(binary="no-such-claude", runner=FakeRunner(raises=FileNotFoundError()))
    with pytest.raises(LLMUnavailableError, match="not found"):
        provider.complete(REQUEST)


def test_timeout():
    provider = ClaudeCodeProvider(runner=FakeRunner(raises=subprocess.TimeoutExpired("claude", 5)), timeout_seconds=5)
    with pytest.raises(LLMTimeoutError):
        provider.complete(REQUEST)


def test_not_logged_in_is_unavailable():
    stdout = json.dumps({"type": "result", "is_error": True, "result": "Invalid API key · Please run /login"})
    with pytest.raises(LLMUnavailableError, match="not logged in"):
        ClaudeCodeProvider(runner=FakeRunner(stdout, returncode=1)).complete(REQUEST)


def test_other_cli_error_is_response_error():
    stdout = json.dumps({"type": "result", "is_error": True, "result": "Overloaded"})
    with pytest.raises(LLMResponseError, match="Overloaded"):
        ClaudeCodeProvider(runner=FakeRunner(stdout, returncode=1)).complete(REQUEST)


def test_non_json_output_with_failure_exit():
    with pytest.raises(LLMUnavailableError, match="exit 2"):
        ClaudeCodeProvider(runner=FakeRunner("boom", returncode=2, stderr="unknown option")).complete(REQUEST)


def test_non_json_output_with_success_exit():
    with pytest.raises(LLMResponseError, match="not JSON"):
        ClaudeCodeProvider(runner=FakeRunner("plain text")).complete(REQUEST)


def test_empty_answer_is_error():
    with pytest.raises(LLMResponseError, match="empty"):
        ClaudeCodeProvider(runner=FakeRunner(ok_json("   "))).complete(REQUEST)


# ---------- DailyCallLimiter ----------


def test_limiter_blocks_after_limit(tmp_path: Path):
    limiter = DailyCallLimiter(tmp_path / "db.sqlite", limit=2, today=lambda: date(2026, 1, 1))
    assert limiter.acquire() == 1
    assert limiter.acquire() == 2
    with pytest.raises(LLMQuotaError):
        limiter.acquire()
    assert limiter.used_today() == 2


def test_limiter_resets_next_day(tmp_path: Path):
    day = {"value": date(2026, 1, 1)}
    limiter = DailyCallLimiter(tmp_path / "db.sqlite", limit=1, today=lambda: day["value"])
    limiter.acquire()
    day["value"] = date(2026, 1, 2)
    assert limiter.acquire() == 1


def test_limiter_survives_restart(tmp_path: Path):
    today = lambda: date(2026, 1, 1)  # noqa: E731
    DailyCallLimiter(tmp_path / "db.sqlite", limit=1, today=today).acquire()
    with pytest.raises(LLMQuotaError):
        DailyCallLimiter(tmp_path / "db.sqlite", limit=1, today=today).acquire()


# ---------- LLMService ----------


def test_service_audits_without_text(audit: AuditLogger):
    service = LLMService(MockProvider(lambda r: "ANSWER-TEXT"), audit)
    service.complete(REQUEST, purpose="test")

    event = audit.read_events()[-1]
    assert (event.action, event.target, event.outcome) == ("llm.complete", "mock:test", "allowed")
    raw = audit.log_path.read_text()
    assert "SECRET-PROMPT-TEXT" not in raw and "ANSWER-TEXT" not in raw


def test_service_quota_denied_and_provider_not_called(audit: AuditLogger, tmp_path: Path):
    provider = MockProvider()
    limiter = DailyCallLimiter(tmp_path / "db.sqlite", limit=1)
    service = LLMService(provider, audit, limiter)
    service.complete(REQUEST, "a")
    with pytest.raises(LLMQuotaError):
        service.complete(REQUEST, "b")
    assert len(provider.calls) == 1
    assert audit.read_events()[-1].outcome == "denied"


def test_service_records_provider_errors(audit: AuditLogger):
    provider = ClaudeCodeProvider(runner=FakeRunner(raises=FileNotFoundError()))
    with pytest.raises(LLMUnavailableError):
        LLMService(provider, audit).complete(REQUEST, "x")
    assert audit.read_events()[-1].outcome == "error"


# ---------- factory ----------


def test_default_provider_is_mock(tmp_path: Path, audit: AuditLogger):
    service = build_llm_service(Settings(_env_file=None, approvals_db_path=tmp_path / "a.db"), audit)
    assert service.provider.name == "mock"
    assert service.limiter is None


def test_claude_code_provider_from_settings(tmp_path: Path, audit: AuditLogger):
    settings = Settings(
        _env_file=None,
        llm_provider="claude_code",
        llm_model="sonnet",
        llm_daily_call_limit=7,
        approvals_db_path=tmp_path / "a.db",
    )
    service = build_llm_service(settings, audit)
    assert isinstance(service.provider, ClaudeCodeProvider)
    assert service.provider.model == "sonnet"
    assert service.limiter is not None and service.limiter.limit == 7


def test_unknown_provider_rejected():
    with pytest.raises(ValueError):
        Settings(_env_file=None, llm_provider="gpt-free-forever")

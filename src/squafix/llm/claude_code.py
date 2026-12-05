"""ClaudeCodeProvider: uses the local Claude Code CLI (`claude -p`) as a text-only model.

Runs under your Claude subscription login, so calls count toward your plan's
usage limits (shared with claude.ai). Intended for personal, local use only:
Anthropic does not allow offering claude.ai login inside products for others.

Lockdown (Claude Code is a full agent; we only want its text answer):
  --tools ""                no built-in tools: cannot read/edit files or run Bash
  --strict-mcp-config       no MCP servers (none are passed)
  --disable-slash-commands  no skills or commands
  --permission-mode dontAsk anything that would need approval is denied
  --no-session-persistence  nothing saved to ~/.claude
  cwd = empty temp folder   your repositories are not in its working directory
  prompt via stdin          file contents never appear in `ps` output
  ANTHROPIC_API_KEY removed so it cannot silently bill an API account
"""

import json
import os
import subprocess
import tempfile
import time
from collections.abc import Callable
from typing import Any

from squafix.core.logging import get_logger
from squafix.llm.base import LLMProvider
from squafix.llm.errors import LLMResponseError, LLMTimeoutError, LLMUnavailableError
from squafix.llm.models import LLMRequest, LLMResponse

logger = get_logger(__name__)

# Injectable for tests: same signature as subprocess.run.
Runner = Callable[..., subprocess.CompletedProcess[str]]

STRIPPED_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
MAX_STDERR_IN_ERROR = 300


class ClaudeCodeProvider(LLMProvider):
    name = "claude_code"

    def __init__(
        self,
        binary: str = "claude",
        model: str | None = None,
        timeout_seconds: int = 120,
        runner: Runner = subprocess.run,
    ) -> None:
        self.binary = binary
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._run = runner

    def build_command(self, request: LLMRequest) -> list[str]:
        cmd = [
            self.binary,
            "-p",
            "--output-format", "json",
            "--tools", "",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--permission-mode", "dontAsk",
            "--no-session-persistence",
            "--system-prompt", request.system,
        ]
        if self.model:
            cmd += ["--model", self.model]
        return cmd

    def complete(self, request: LLMRequest) -> LLMResponse:
        cmd = self.build_command(request)
        env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV_VARS}
        started = time.monotonic()

        with tempfile.TemporaryDirectory(prefix="squafix-llm-") as sandbox:
            try:
                proc = self._run(
                    cmd,
                    input=request.prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                    cwd=sandbox,
                    env=env,
                    check=False,
                )
            except FileNotFoundError:
                raise LLMUnavailableError(
                    f"Claude Code CLI not found: '{self.binary}'. Install it or set SQUAFIX_CLAUDE_CODE_BINARY."
                ) from None
            except subprocess.TimeoutExpired:
                raise LLMTimeoutError(f"Claude Code did not answer within {self.timeout_seconds}s") from None

        duration_ms = int((time.monotonic() - started) * 1000)
        data = _parse_json(proc.stdout)

        if data is None:
            detail = (proc.stderr or proc.stdout or "").strip()[:MAX_STDERR_IN_ERROR]
            if proc.returncode != 0:
                raise LLMUnavailableError(f"Claude Code failed (exit {proc.returncode}): {detail}")
            raise LLMResponseError("Claude Code returned output that is not JSON")

        if data.get("is_error") or proc.returncode != 0:
            message = str(data.get("result") or data.get("subtype") or "unknown error")[:MAX_STDERR_IN_ERROR]
            if _looks_like_auth_problem(message):
                raise LLMUnavailableError(f"Claude Code is not logged in: {message}. Run `claude` once and /login.")
            raise LLMResponseError(f"Claude Code error: {message}")

        text = data.get("result")
        if not isinstance(text, str) or not text.strip():
            raise LLMResponseError("Claude Code returned an empty answer")

        cost = data.get("total_cost_usd")
        return LLMResponse(
            text=text,
            provider=self.name,
            model=self.model or _main_model(data.get("modelUsage")),
            duration_ms=duration_ms,
            cost_usd=float(cost) if isinstance(cost, int | float) else None,
        )


def _parse_json(stdout: str) -> dict[str, Any] | None:
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _looks_like_auth_problem(message: str) -> bool:
    lowered = message.lower()
    return any(word in lowered for word in ("log in", "login", "not authenticated", "invalid api key", "oauth"))


def _main_model(model_usage: Any) -> str | None:
    """Claude Code may use several models in one run; report the one that wrote the most."""
    if not isinstance(model_usage, dict) or not model_usage:
        return None

    def output_tokens(name: str) -> int:
        usage = model_usage.get(name)
        value = usage.get("outputTokens", 0) if isinstance(usage, dict) else 0
        return value if isinstance(value, int) else 0

    return max(model_usage, key=output_tokens)

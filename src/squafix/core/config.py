"""Typed application configuration loaded from environment variables / .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_TOKEN_LENGTH = 16

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
Environment = Literal["development", "test", "production"]
LLMProviderName = Literal["mock", "claude_code"]


class Settings(BaseSettings):
    """All SQUAFIX settings. Every env var is prefixed with SQUAFIX_."""

    model_config = SettingsConfigDict(
        env_prefix="SQUAFIX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "SQUAFIX"
    env: Environment = "development"
    log_level: LogLevel = "INFO"

    # --- API authentication (hardening) ---
    # When set, every API call needs "Authorization: Bearer <token>" (the dashboard asks
    # for it). Required when env=production. Generate one with:
    #   python -c "import secrets; print(secrets.token_urlsafe(32))"
    api_token: SecretStr | None = Field(default=None)

    # --- Workspace safety (M1) ---
    # Only folders listed here can ever be read. Empty list = nothing is readable.
    # Env format (JSON list): SQUAFIX_WORKSPACE_ROOTS='["/home/me/projects/app"]'
    workspace_roots: list[Path] = Field(default_factory=list)
    # Files bigger than this are refused (protects memory on a small laptop).
    max_file_bytes: int = Field(default=1_000_000, gt=0)
    # Append-only JSON Lines file recording every workspace access attempt.
    audit_log_path: Path = Path("logs/audit.jsonl")

    # --- Permissions & approvals (M3) ---
    # SQLite file that stores approval requests (survives restarts).
    approvals_db_path: Path = Path("data/squafix.db")
    # An approval not used within this time expires and must be requested again.
    approval_ttl_minutes: int = Field(default=30, gt=0, le=1440)

    # --- Approved file writes (M3.1) ---
    # Originals are copied here before being overwritten (outside the workspace).
    backup_dir: Path = Path("data/backups")

    # --- LLM providers (M4) ---
    # "mock" (default) never calls a real model. "claude_code" uses your local
    # Claude Code CLI and your Claude subscription login (counts toward its limits).
    llm_provider: LLMProviderName = "mock"
    claude_code_binary: str = "claude"
    llm_model: str | None = None  # e.g. "sonnet"; None = Claude Code's default
    llm_timeout_seconds: int = Field(default=120, ge=5, le=600)
    # Hard cap on real LLM calls per UTC day, so a loop can't burn your quota.
    llm_daily_call_limit: int = Field(default=50, ge=1, le=1000)
    # Max characters of repository context sent with one question.
    ask_context_chars: int = Field(default=60_000, ge=1_000, le=400_000)

    # --- Test runner (M5.1) ---
    # Interpreter used to run pytest. None = the workspace's .venv/venv python if
    # present, otherwise the interpreter running SQUAFIX.
    test_python: str | None = None
    test_timeout_seconds: int = Field(default=300, ge=10, le=1800)
    # Max characters of stdout/stderr kept in a report (the tail is kept).
    test_output_chars: int = Field(default=20_000, ge=1_000, le=200_000)

    @field_validator("api_token", mode="before")
    @classmethod
    def _blank_token_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("api_token")
    @classmethod
    def _token_strength(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_TOKEN_LENGTH:
            raise ValueError(f"api_token must be at least {MIN_TOKEN_LENGTH} characters")
        return value

    @model_validator(mode="after")
    def _production_needs_token(self) -> "Settings":
        if self.env == "production" and self.api_token is None:
            raise ValueError("SQUAFIX_API_TOKEN is required when SQUAFIX_ENV=production")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance (read env once per process)."""
    return Settings()

"""Typed application configuration loaded from environment variables / .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
Environment = Literal["development", "test", "production"]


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


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance (read env once per process)."""
    return Settings()

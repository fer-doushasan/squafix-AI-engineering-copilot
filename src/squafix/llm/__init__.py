"""Provider-neutral LLM access. Providers return text only — they never act."""

from squafix.llm.base import LLMProvider
from squafix.llm.claude_code import ClaudeCodeProvider
from squafix.llm.errors import (
    LLMError,
    LLMQuotaError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from squafix.llm.mock import MockProvider
from squafix.llm.models import LLMRequest, LLMResponse
from squafix.llm.service import DailyCallLimiter, LLMService, build_llm_service

__all__ = [
    "ClaudeCodeProvider",
    "DailyCallLimiter",
    "LLMError",
    "LLMProvider",
    "LLMQuotaError",
    "LLMRequest",
    "LLMResponse",
    "LLMResponseError",
    "LLMService",
    "LLMTimeoutError",
    "LLMUnavailableError",
    "MockProvider",
    "build_llm_service",
]

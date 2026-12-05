"""MockProvider: deterministic, free, offline. Used by tests and as the default."""

from collections.abc import Callable

from squafix.llm.base import LLMProvider
from squafix.llm.models import LLMRequest, LLMResponse

Responder = Callable[[LLMRequest], str]


def _default_responder(request: LLMRequest) -> str:
    last_line = request.prompt.strip().splitlines()[-1][:200]
    return f"[mock answer] No real model was called. Last prompt line: {last_line}"


class MockProvider(LLMProvider):
    name = "mock"

    def __init__(self, responder: Responder = _default_responder) -> None:
        self.responder = responder
        self.calls: list[LLMRequest] = []  # inspect in tests

    @property
    def is_default(self) -> bool:
        """True when no scripted responder was given (it cannot produce real output)."""
        return self.responder is _default_responder

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        return LLMResponse(text=self.responder(request), provider=self.name, model="mock", duration_ms=0)

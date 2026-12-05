"""The LLMProvider interface every backend implements."""

from abc import ABC, abstractmethod

from squafix.llm.models import LLMRequest, LLMResponse


class LLMProvider(ABC):
    """A text-in, text-out model backend.

    Contract: a provider ONLY returns text. It must never read or change
    files, run commands, or use the network on its own behalf. Anything that
    changes state goes through SQUAFIX's approval system instead.
    """

    name: str

    @abstractmethod
    def complete(self, request: LLMRequest) -> LLMResponse:
        """Return the model's answer, or raise an LLMError subclass."""

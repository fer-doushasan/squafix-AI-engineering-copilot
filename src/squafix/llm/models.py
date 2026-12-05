"""Provider-neutral request/response models."""

from pydantic import BaseModel, Field


class LLMRequest(BaseModel):
    system: str = Field(min_length=1, description="Instructions for the model")
    prompt: str = Field(min_length=1, description="The user turn, including any context")


class LLMResponse(BaseModel):
    text: str
    provider: str
    model: str | None = None
    duration_ms: int
    cost_usd: float | None = None  # provider-reported estimate, if any

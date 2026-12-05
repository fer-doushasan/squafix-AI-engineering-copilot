"""Shared building blocks for agents: real-model check, JSON extraction, review findings."""

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from squafix.llm import LLMResponseError, LLMService, LLMUnavailableError, MockProvider

Severity = Literal["critical", "major", "minor", "info"]
Category = Literal["bug", "security", "performance", "reliability", "maintainability", "style", "config"]
SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2, "info": 3}


def require_real_model(llm: LLMService, agent: str) -> None:
    """Agents need real output; the default mock only echoes."""
    if isinstance(llm.provider, MockProvider) and llm.provider.is_default:
        raise LLMUnavailableError(f"the {agent} needs a real model; set SQUAFIX_LLM_PROVIDER=claude_code")


def extract_json_object(text: str, agent: str) -> dict[str, Any]:
    """Pull one JSON object out of a model answer (tolerates ```json fences / stray prose)."""
    cleaned = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise LLMResponseError(f"{agent}: model did not return a JSON object")
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        raise LLMResponseError(f"{agent}: model returned invalid JSON") from None
    if not isinstance(data, dict):
        raise LLMResponseError(f"{agent}: model returned JSON that is not an object")
    return data


def numbered(content: str) -> str:
    """Prefix line numbers so the model can cite exact lines."""
    return "\n".join(f"{i:>5}| {line}" for i, line in enumerate(content.splitlines(), start=1))


class Finding(BaseModel):
    file: str = Field(max_length=1024)
    line: int | None = Field(default=None, ge=1)
    severity: Severity
    category: Category
    title: str = Field(max_length=300)
    explanation: str = Field(default="", max_length=3_000)
    suggestion: str = Field(default="", max_length=3_000)
    source: Literal["llm", "static"] = "llm"


def sort_findings(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (SEVERITY_ORDER[f.severity], f.file, f.line or 0))


def keep_grounded(findings: list[Finding], line_counts: dict[str, int]) -> tuple[list[Finding], int]:
    """Drop findings about files the model was not shown; clear impossible line numbers.

    Returns (kept, dropped_count). Guards against hallucinated files/lines.
    """
    kept: list[Finding] = []
    dropped = 0
    for finding in findings:
        if finding.file not in line_counts:
            dropped += 1
            continue
        if finding.line is not None and finding.line > line_counts[finding.file]:
            finding = finding.model_copy(update={"line": None})
        kept.append(finding)
    return kept, dropped

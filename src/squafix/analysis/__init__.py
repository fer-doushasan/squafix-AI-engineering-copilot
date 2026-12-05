"""Repository analysis built on top of the safe workspace reader (no LLM yet)."""

from squafix.analysis.summary import LanguageStat, RepoSummary, summarize_repo

__all__ = ["LanguageStat", "RepoSummary", "summarize_repo"]

"""Deterministic repo summary: file counts, languages, detected tooling.

Uses only file *names and sizes* — never file contents — so it is fast,
cheap, and safe to run on any approved workspace.
"""

from collections import defaultdict
from fnmatch import fnmatch
from pathlib import PurePosixPath

from pydantic import BaseModel

from squafix.workspace import DirEntry, WalkResult, WorkspaceReader

LANGUAGE_BY_EXTENSION: dict[str, str] = {
    ".py": "Python",
    ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript",
    ".html": "HTML", ".htm": "HTML",
    ".css": "CSS", ".scss": "CSS",
    ".json": "JSON",
    ".yml": "YAML", ".yaml": "YAML",
    ".toml": "TOML",
    ".md": "Markdown",
    ".sql": "SQL",
    ".sh": "Shell", ".bash": "Shell",
    ".java": "Java", ".kt": "Kotlin",
    ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".cs": "C#",
}

# (glob on workspace-relative path, label). A bare name matches in any folder.
TOOLING_MARKERS: tuple[tuple[str, str], ...] = (
    ("pyproject.toml", "Python (pyproject)"),
    ("requirements*.txt", "Python (requirements.txt)"),
    ("package.json", "Node.js"),
    ("Dockerfile*", "Docker"),
    ("docker-compose*.y*ml", "Docker Compose"),
    ("compose.y*ml", "Docker Compose"),
    ("pytest.ini", "Pytest"),
    ("conftest.py", "Pytest"),
    ("playwright.config.*", "Playwright"),
    ("cypress.config.*", "Cypress"),
    (".github/workflows/*.y*ml", "GitHub Actions"),
    (".gitlab-ci.yml", "GitLab CI"),
    ("Makefile", "Make"),
)


class LanguageStat(BaseModel):
    language: str
    files: int
    bytes: int


class RepoSummary(BaseModel):
    workspace_id: str
    total_files: int
    total_dirs: int
    total_bytes: int
    languages: list[LanguageStat]  # most files first
    detected_tooling: list[str]  # sorted, unique
    top_level: list[str]  # names in the root folder; folders end with "/"
    hidden_count: int  # entries hidden by the safety guard
    truncated: bool  # True if the repo was too big to scan fully


def summarize_repo(workspace_id: str, reader: WorkspaceReader, max_entries: int = 5_000) -> RepoSummary:
    return summarize_walk(workspace_id, reader.walk(max_entries=max_entries))


def summarize_walk(workspace_id: str, walk: WalkResult) -> RepoSummary:
    """Build the summary from an existing walk (avoids walking the repo twice)."""
    files = [e for e in walk.entries if not e.is_dir]
    dirs = [e for e in walk.entries if e.is_dir]

    return RepoSummary(
        workspace_id=workspace_id,
        total_files=len(files),
        total_dirs=len(dirs),
        total_bytes=sum(e.size_bytes or 0 for e in files),
        languages=_language_stats(files),
        detected_tooling=_detect_tooling(files),
        top_level=sorted(
            ((e.name + "/" if e.is_dir else e.name) for e in walk.entries if "/" not in e.path),
            key=str.lower,
        ),
        hidden_count=walk.hidden_count,
        truncated=walk.truncated,
    )


def _language_stats(files: list[DirEntry]) -> list[LanguageStat]:
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for entry in files:
        language = LANGUAGE_BY_EXTENSION.get(PurePosixPath(entry.name).suffix.lower())
        if language:
            counts[language][0] += 1
            counts[language][1] += entry.size_bytes or 0
    stats = [LanguageStat(language=lang, files=n, bytes=b) for lang, (n, b) in counts.items()]
    return sorted(stats, key=lambda s: (-s.files, s.language))


def _detect_tooling(files: list[DirEntry]) -> list[str]:
    found: set[str] = set()
    for entry in files:
        for pattern, label in TOOLING_MARKERS:
            target = entry.path if "/" in pattern else entry.name
            if fnmatch(target, pattern):
                found.add(label)
    return sorted(found)

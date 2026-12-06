"""Which names are hidden or forbidden inside a workspace."""

from fnmatch import fnmatch

from pydantic import BaseModel, Field

# Folders skipped during analysis (noise, generated, or VCS internals).
DEFAULT_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git", ".hg", ".svn",
        "node_modules", "vendor",  # JS / PHP (Composer) / Go dependencies
        ".venv", "venv", "env",
        "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
        "build", "dist", ".next", ".nuxt", ".output", "coverage", "htmlcov",
        ".idea", ".vscode",
    }
)

# Folders that typically hold credentials — never readable.
DEFAULT_SECRET_DIRS: frozenset[str] = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker"})

# File-name patterns (case-insensitive) that may contain secrets.
DEFAULT_SECRET_FILE_PATTERNS: tuple[str, ...] = (
    ".env", ".env.*", "*.env",
    "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "credentials", "credentials.*", "secrets.*", "*secret*.json", "*secrets*.y*ml",
    ".npmrc", ".pypirc", ".netrc", ".git-credentials", ".htpasswd",
    "terraform.tfstate*", "*.tfvars",
)

# Templates that only document variable *names* — safe and useful to read.
DEFAULT_SAFE_TEMPLATES: frozenset[str] = frozenset(
    {".env.example", ".env.sample", ".env.template", ".env.dist"}
)


class AccessPolicy(BaseModel):
    ignored_dirs: frozenset[str] = DEFAULT_IGNORED_DIRS
    secret_dirs: frozenset[str] = DEFAULT_SECRET_DIRS
    secret_file_patterns: tuple[str, ...] = DEFAULT_SECRET_FILE_PATTERNS
    safe_templates: frozenset[str] = DEFAULT_SAFE_TEMPLATES
    max_file_bytes: int = Field(default=1_000_000, gt=0)

    def is_secret_file(self, name: str) -> bool:
        lowered = name.lower()
        if lowered in {t.lower() for t in self.safe_templates}:
            return False
        return any(fnmatch(lowered, pattern) for pattern in self.secret_file_patterns)

    def denial_reason(self, parts: tuple[str, ...]) -> str | None:
        """Return why a workspace-relative path is blocked, or None if allowed.

        `parts` are the path components relative to the workspace root,
        e.g. ("src", "app", "main.py").
        """
        # Compare case-insensitively: on Windows drives (/mnt/c) ".GIT" == ".git".
        secret_dirs = {d.lower() for d in self.secret_dirs}
        ignored_dirs = {d.lower() for d in self.ignored_dirs}
        for index, part in enumerate(parts):
            is_last = index == len(parts) - 1
            lowered = part.lower()
            if lowered in secret_dirs:
                return f"secret directory '{part}'"
            if lowered in ignored_dirs:
                return f"ignored directory '{part}'"
            if is_last and self.is_secret_file(part):
                return f"possible secret file '{part}'"
        return None

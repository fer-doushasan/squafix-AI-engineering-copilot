"""WorkspaceGuard: turns an untrusted path into a safe, verified real path."""

import os.path
from pathlib import Path

from squafix.workspace.errors import AccessDeniedError, PathNotFoundError, WorkspaceError
from squafix.workspace.policy import AccessPolicy


class WorkspaceGuard:
    """Every path must pass `resolve()` before anything touches the disk.

    Checks, in order:
      1. Path is well-formed (no null bytes) and exists.
      2. After following symlinks, it is still inside the workspace root
         (blocks `../../etc/passwd` and symlink escapes).
      3. Neither the path as requested nor its real target is in an
         ignored/secret directory or looks like a secret file
         (blocks `link -> .env` tricks).
    """

    def __init__(self, root: Path, policy: AccessPolicy | None = None) -> None:
        resolved = Path(root).expanduser().resolve()
        if not resolved.is_dir():
            raise WorkspaceError(f"workspace root is not a directory: {root}")
        self.root = resolved
        self.policy = policy or AccessPolicy()

    def resolve(self, path: str | Path) -> Path:
        raw = str(path)
        if "\x00" in raw:
            raise AccessDeniedError("path contains a null byte")

        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate

        # Check the *requested* path (lexically, before symlinks are followed).
        requested_parts = self._relative_parts(Path(os.path.normpath(candidate)), raw)
        self._check_policy(requested_parts, raw)

        try:
            real = candidate.resolve(strict=True)
        except FileNotFoundError:
            raise PathNotFoundError(f"path not found: {raw}") from None
        except (OSError, RuntimeError) as exc:  # e.g. symlink loop
            raise WorkspaceError(f"cannot resolve path: {raw} ({exc.__class__.__name__})") from None

        # Check the *real* target too (symlinks may point somewhere forbidden).
        self._check_policy(self._relative_parts(real, raw), raw)
        return real

    def resolve_for_write(self, path: str | Path) -> Path:
        """Validate a path that is about to be written (file may not exist yet).

        Same rules as `resolve()`, plus:
          - the parent folder must already exist (no silent mkdir);
          - the target must not be a symlink (no writing "through" links);
          - the target must be a regular file if it exists;
          - the workspace root itself can never be the target.
        """
        raw = str(path)
        if "\x00" in raw:
            raise AccessDeniedError("path contains a null byte")

        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate
        normalized = Path(os.path.normpath(candidate))

        parts = self._relative_parts(normalized, raw)
        if not parts:
            raise AccessDeniedError(f"cannot write to the workspace root: {raw}")
        self._check_policy(parts, raw)

        parent = self.resolve(normalized.parent)  # strict: must exist, real path checked
        if not parent.is_dir():
            raise WorkspaceError(f"parent is not a directory: {raw}")

        target = parent / normalized.name
        self._check_policy(self._relative_parts(target, raw), raw)
        if target.is_symlink():
            raise AccessDeniedError(f"refusing to write through a symlink: {raw}")
        if target.exists() and not target.is_file():
            raise WorkspaceError(f"not a regular file: {raw}")
        return target

    def relative(self, real_path: Path) -> str:
        """Workspace-relative POSIX path for display ('.' for the root)."""
        rel = real_path.relative_to(self.root).as_posix()
        return rel or "."

    def _relative_parts(self, path: Path, raw: str) -> tuple[str, ...]:
        if not path.is_relative_to(self.root):
            raise AccessDeniedError(f"path is outside the workspace: {raw}")
        return path.relative_to(self.root).parts

    def _check_policy(self, parts: tuple[str, ...], raw: str) -> None:
        reason = self.policy.denial_reason(parts)
        if reason:
            raise AccessDeniedError(f"{reason}: {raw}")


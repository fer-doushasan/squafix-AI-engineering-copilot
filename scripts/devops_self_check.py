"""Run SQUAFIX's DevOps static checks on this repository; exit 1 on critical/major findings.

Used by CI. No LLM call, nothing is built or executed:

    python scripts/devops_self_check.py [repo_root]
"""

import sys
from pathlib import Path

from squafix.agents.devops_checks import check_devops_file, devops_kind
from squafix.workspace.policy import DEFAULT_IGNORED_DIRS

FAIL_ON = {"critical", "major"}


def main(root: Path) -> int:
    files = sorted(
        p for p in root.rglob("*")
        if p.is_file()
        and not any(part in DEFAULT_IGNORED_DIRS for part in p.relative_to(root).parts)
        and devops_kind(p.relative_to(root).as_posix()) is not None
    )
    failures = 0
    for path in files:
        rel = path.relative_to(root).as_posix()
        for f in check_devops_file(rel, path.read_text(encoding="utf-8")):
            where = f"{f.file}:{f.line}" if f.line else f.file
            print(f"{f.severity.upper():8} {where}  {f.title}")
            failures += f.severity in FAIL_ON
    print(f"checked {len(files)} file(s); {failures} critical/major finding(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()))

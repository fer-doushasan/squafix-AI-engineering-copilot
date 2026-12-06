"""Deterministic static checks for Dockerfiles, compose files and GitHub Actions workflows.

Line-based on purpose: no YAML/Dockerfile parser dependency, files are only read,
never built or executed. Each rule is conservative: it should rarely fire on safe config.
"""

import re
from pathlib import PurePosixPath
from typing import Literal

from squafix.agents.common import Category, Finding, Severity

Kind = Literal["dockerfile", "compose", "workflow"]

SECRET_NAME = re.compile(r"(password|passwd|secret|token|api[_-]?key|private[_-]?key|access[_-]?key)", re.I)


def devops_kind(path: str) -> Kind | None:
    """Which kind of DevOps file this path is, or None."""
    p = PurePosixPath(path)
    name = p.name.lower()
    if name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile"):
        return "dockerfile"
    if re.fullmatch(r"(docker-)?compose([.-][\w.-]+)?\.ya?ml", name):
        return "compose"
    parts = [x.lower() for x in p.parts]
    if len(parts) >= 3 and parts[-3:-1] == [".github", "workflows"] and name.endswith((".yml", ".yaml")):
        return "workflow"
    return None


def _f(path: str, line: int | None, severity: Severity, category: Category, title: str,
       explanation: str, suggestion: str) -> Finding:
    return Finding(file=path, line=line, severity=severity, category=category, title=title,
                   explanation=explanation, suggestion=suggestion, source="static")


def _strip_comment(line: str) -> str:
    return line.split(" #", 1)[0] if not line.lstrip().startswith("#") else ""


def _is_literal_value(value: str) -> bool:
    """True for a real value; False for empty or a reference like ${VAR} / ${{ secrets.X }}."""
    value = value.strip().strip("'\"")
    return bool(value) and not value.startswith("$")


def _unpinned_image(ref: str) -> bool:
    ref = ref.strip().strip("'\"")
    if not ref or ref.lower() == "scratch" or "$" in ref or "@sha256:" in ref:
        return False
    last = ref.rsplit("/", 1)[-1]
    return ":" not in last or last.endswith(":latest")


# --- Dockerfile ----------------------------------------------------------------


def check_dockerfile(path: str, content: str) -> list[Finding]:
    findings: list[Finding] = []
    last_user: tuple[int, str] | None = None
    stage_names: set[str] = set()
    for no, raw in enumerate(content.splitlines(), start=1):
        line = _strip_comment(raw).strip()
        if not line:
            continue
        instr, _, rest = line.partition(" ")
        instr = instr.upper()
        if instr == "FROM":
            tokens = [t for t in rest.split() if not t.startswith("--")]
            image = tokens[0] if tokens else ""
            if len(tokens) >= 3 and tokens[1].lower() == "as":
                stage_names.add(tokens[2].lower())
            if image.lower() not in stage_names and _unpinned_image(image):
                findings.append(_f(path, no, "minor", "reliability", f"Unpinned base image '{image}'",
                                   "Without a fixed tag the build can change silently when the image is updated.",
                                   "Pin a version tag (e.g. python:3.12-slim) or a digest (@sha256:...)."))
        elif instr == "USER":
            last_user = (no, rest.strip())
        elif instr == "ADD" and re.search(r"https?://", rest):
            findings.append(_f(path, no, "minor", "security", "ADD downloads a remote file",
                               "ADD with a URL fetches content without checksum verification.",
                               "Download in a RUN step with a checksum check, or COPY a vendored file."))
        elif instr in {"ENV", "ARG"}:
            for name, value in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*[= ]\s*(\S+)", rest):
                if SECRET_NAME.search(name) and _is_literal_value(value):
                    findings.append(_f(path, no, "critical", "security", f"Secret '{name}' baked into the image",
                                       f"{instr} values are stored in the image layers and visible to anyone with the image.",
                                       "Pass secrets at runtime or use BuildKit secrets (RUN --mount=type=secret)."))
        if instr == "RUN" and re.search(r"(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z)?sh\b", rest):
            findings.append(_f(path, no, "major", "security", "Remote script piped into a shell",
                               "curl|sh runs whatever the server returns, with no integrity check.",
                               "Download the script, verify its checksum, then run it."))
    if last_user is None:
        findings.append(_f(path, None, "major", "security", "Container runs as root",
                           "No USER instruction: the process runs as root inside the container.",
                           "Create an unprivileged user and add `USER <name>` before the final CMD."))
    elif last_user[1].split(":")[0] in {"root", "0"}:
        findings.append(_f(path, last_user[0], "major", "security", "Container runs as root",
                           "The final USER is root.", "Switch to an unprivileged user at the end."))
    return findings


# --- docker-compose -------------------------------------------------------------


def check_compose(path: str, content: str) -> list[Finding]:
    findings: list[Finding] = []
    in_env = False
    env_indent = 0
    for no, raw in enumerate(content.splitlines(), start=1):
        line = _strip_comment(raw)
        stripped = line.strip()
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip())
        if in_env and indent <= env_indent:
            in_env = False

        if re.match(r"privileged:\s*['\"]?true", stripped, re.I):
            findings.append(_f(path, no, "critical", "security", "Privileged container",
                               "privileged: true gives the container almost full control of the host.",
                               "Remove it; grant only the specific capabilities needed with cap_add."))
        elif re.match(r"network_mode:\s*['\"]?host", stripped, re.I):
            findings.append(_f(path, no, "major", "security", "Host network mode",
                               "The container shares the host network stack and bypasses port isolation.",
                               "Use a bridge network and publish only the needed ports."))
        elif m := re.match(r"image:\s*(\S+)", stripped):
            if _unpinned_image(m.group(1)):
                findings.append(_f(path, no, "minor", "reliability", f"Unpinned image '{m.group(1)}'",
                                   "Without a fixed tag, deployments can change silently.",
                                   "Pin a version tag or digest."))
        if "/var/run/docker.sock" in stripped:
            findings.append(_f(path, no, "critical", "security", "Docker socket mounted",
                               "Access to docker.sock is equivalent to root on the host.",
                               "Do not mount the Docker socket; use a dedicated, restricted API proxy if required."))

        if re.match(r"environment:\s*$", stripped):
            in_env, env_indent = True, indent
            continue
        if in_env:
            item = stripped[2:] if stripped.startswith("- ") else stripped
            m = re.match(r"['\"]?([A-Za-z_][A-Za-z0-9_]*)\s*[=:]\s*(.*)$", item)
            if m and SECRET_NAME.search(m.group(1)) and _is_literal_value(m.group(2)):
                findings.append(_f(path, no, "critical", "security", f"Secret '{m.group(1)}' in compose file",
                                   "A literal secret value is committed with the compose file.",
                                   "Reference it instead (${VAR} from an untracked .env, or compose secrets)."))
    return findings


# --- GitHub Actions ----------------------------------------------------------------

UNTRUSTED_EXPR = re.compile(
    r"\$\{\{\s*github\.(head_ref|event\.(issue|pull_request|comment|review|review_comment|discussion|head_commit|pages)"
    r"[\w.]*\.(title|body|ref|label|message|name|email|default_branch))\s*\}\}"
)


def check_workflow(path: str, content: str) -> list[Finding]:
    findings: list[Finding] = []
    has_permissions = False
    for no, raw in enumerate(content.splitlines(), start=1):
        line = _strip_comment(raw)
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(r"permissions:", stripped):
            has_permissions = True
            if re.match(r"permissions:\s*['\"]?write-all", stripped):
                findings.append(_f(path, no, "major", "security", "Workflow token has write-all permissions",
                                   "Every job can write to the repository, packages and more.",
                                   "Grant only what is needed, e.g. `permissions: contents: read`."))
        if re.match(r"pull_request_target\b", stripped.lstrip("- ")) or re.search(r"\[.*pull_request_target.*\]", stripped):
            findings.append(_f(path, no, "major", "security", "pull_request_target trigger",
                               "It runs with repository secrets on code from forks; checking out the PR head is dangerous.",
                               "Use pull_request, or never check out or run the PR's code in this workflow."))
        if m := re.match(r"-?\s*uses:\s*['\"]?([^\s'\"]+)", stripped):
            ref = m.group(1)
            if not ref.startswith(("./", "docker://")):
                version = ref.split("@", 1)[1] if "@" in ref else ""
                if not version or version in {"main", "master", "latest", "HEAD"}:
                    findings.append(_f(path, no, "major", "security", f"Action '{ref}' not pinned",
                                       "A branch reference runs whatever is pushed there next.",
                                       "Pin to a full commit SHA (or at least a release tag)."))
                elif not re.fullmatch(r"[0-9a-f]{40}", version):
                    findings.append(_f(path, no, "info", "security", f"Action '{ref}' pinned to a tag",
                                       "Tags can be moved by the action's owner.",
                                       "For third-party actions, pin to a full commit SHA."))
        if UNTRUSTED_EXPR.search(stripped):
            findings.append(_f(path, no, "major", "security", "Untrusted input in an expression",
                               "PR/issue titles, bodies and branch names are attacker-controlled; inside `run:` they "
                               "allow script injection.",
                               "Pass the value through `env:` and use the env variable in the script."))
        if re.search(r"\becho\b.*\$\{\{\s*secrets\.", stripped):
            findings.append(_f(path, no, "critical", "security", "Secret printed in a step",
                               "Echoing secrets can leak them into logs (masking is not guaranteed).",
                               "Never print secrets; pass them via env to the tool that needs them."))
    if not has_permissions:
        findings.append(_f(path, None, "minor", "security", "No explicit permissions",
                           "Without `permissions:` the token gets the repository's default, often read/write.",
                           "Add `permissions: contents: read` at the top and widen per job when needed."))
    return findings


CHECKS = {"dockerfile": check_dockerfile, "compose": check_compose, "workflow": check_workflow}


def check_devops_file(path: str, content: str) -> list[Finding]:
    kind = devops_kind(path)
    return CHECKS[kind](path, content) if kind else []

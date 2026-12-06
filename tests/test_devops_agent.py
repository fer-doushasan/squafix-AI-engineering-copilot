"""DevOps Agent tests: static checks, agent workflow (scripted MockProvider), API."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from squafix.agents import DevOpsAgent, DevOpsReviewRequest
from squafix.agents.devops_checks import check_compose, check_dockerfile, check_workflow, devops_kind
from squafix.core.audit import AuditLogger
from squafix.core.config import Settings
from squafix.llm import LLMResponseError, LLMService, LLMUnavailableError, MockProvider
from squafix.main import create_app
from squafix.workspace import AccessPolicy, WorkspaceError, WorkspaceGuard, WorkspaceReader

BAD_DOCKERFILE = """FROM python:latest
ENV API_KEY=abc123
ADD https://example.com/tool.tar.gz /opt/
RUN curl -fsSL https://get.example.com | sh
CMD ["python", "app.py"]
"""

GOOD_DOCKERFILE = """FROM python:3.12-slim AS build
RUN pip install --no-cache-dir build
FROM build
ARG TOKEN
ENV DB_PASSWORD=${DB_PASSWORD}
RUN useradd -m app
USER app
CMD ["python", "app.py"]
"""

BAD_COMPOSE = """services:
  web:
    image: nginx
    privileged: true
    network_mode: host
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      - DB_PASSWORD=hunter2
      - DEBUG=1
  db:
    image: postgres:16
    environment:
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
      API_TOKEN: "plain"
"""

BAD_WORKFLOW = """name: ci
on:
  pull_request_target:
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@main
      - uses: actions/setup-python@v5
      - uses: someone/tool@0123456789abcdef0123456789abcdef01234567
      - uses: ./local-action
      - run: echo "${{ github.event.pull_request.title }}"
      - run: echo ${{ secrets.DEPLOY_KEY }}
"""


def titles(findings) -> list[str]:
    return [f.title for f in findings]


# ---------- devops_kind ----------


@pytest.mark.parametrize("path,kind", [
    ("Dockerfile", "dockerfile"), ("docker/Dockerfile.prod", "dockerfile"), ("api.dockerfile", "dockerfile"),
    ("docker-compose.yml", "compose"), ("compose.yaml", "compose"), ("docker-compose.override.yml", "compose"),
    (".github/workflows/ci.yml", "workflow"), (".github/workflows/release.yaml", "workflow"),
    ("src/app.py", None), ("workflows/ci.yml", None), ("config.yml", None), (".github/dependabot.yml", None),
])
def test_devops_kind(path, kind):
    assert devops_kind(path) == kind


# ---------- static checks ----------


def test_dockerfile_bad():
    found = check_dockerfile("Dockerfile", BAD_DOCKERFILE)
    t = titles(found)
    assert "Unpinned base image 'python:latest'" in t
    assert "Secret 'API_KEY' baked into the image" in t
    assert "ADD downloads a remote file" in t
    assert "Remote script piped into a shell" in t
    assert "Container runs as root" in t
    assert all(f.source == "static" for f in found)
    assert {f.line for f in found if f.title.startswith("Secret")} == {2}


def test_dockerfile_good_is_clean():
    # stage reference, ARG without value, ${VAR} reference and a non-root USER are all fine
    assert check_dockerfile("Dockerfile", GOOD_DOCKERFILE) == []


def test_dockerfile_final_user_root():
    found = check_dockerfile("Dockerfile", "FROM alpine:3.20\nUSER app\nUSER root\n")
    assert [(f.title, f.line) for f in found] == [("Container runs as root", 3)]


def test_compose_bad():
    found = check_compose("docker-compose.yml", BAD_COMPOSE)
    t = titles(found)
    assert "Unpinned image 'nginx'" in t and "Unpinned image 'postgres:16'" not in t
    assert "Privileged container" in t and "Host network mode" in t and "Docker socket mounted" in t
    assert "Secret 'DB_PASSWORD' in compose file" in t
    assert "Secret 'API_TOKEN' in compose file" in t
    assert "Secret 'POSTGRES_PASSWORD' in compose file" not in t  # ${VAR} reference is fine
    assert not any("DEBUG" in x for x in t)


def test_workflow_bad():
    found = check_workflow(".github/workflows/ci.yml", BAD_WORKFLOW)
    by_title = {f.title: f for f in found}
    assert by_title["Action 'actions/checkout@main' not pinned"].severity == "major"
    assert by_title["Action 'actions/setup-python@v5' pinned to a tag"].severity == "info"
    assert not any("someone/tool" in x or "local-action" in x for x in by_title)
    assert "pull_request_target trigger" in by_title
    assert by_title["Untrusted input in an expression"].line == 12
    assert by_title["Secret printed in a step"].severity == "critical"
    assert "No explicit permissions" in by_title


def test_workflow_write_all_and_permissions():
    found = check_workflow(".github/workflows/a.yml", "on: push\npermissions: write-all\njobs: {}\n")
    assert titles(found) == ["Workflow token has write-all permissions"]
    assert check_workflow(".github/workflows/a.yml", "on: push\npermissions:\n  contents: read\n") == []


# ---------- agent ----------


@pytest.fixture
def devops_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "ops"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text(BAD_WORKFLOW)
    (repo / "Dockerfile").write_text(BAD_DOCKERFILE)
    (repo / "docker-compose.yml").write_text(BAD_COMPOSE)
    (repo / "app.py").write_text("print(1)\n")
    (repo / ".env").write_text("API_KEY=secret\n")
    (repo / "node_modules" / "x").mkdir(parents=True)
    (repo / "node_modules" / "x" / "Dockerfile").write_text("FROM evil\n")
    return repo


@pytest.fixture
def ops_reader(devops_repo: Path, audit: AuditLogger) -> WorkspaceReader:
    return WorkspaceReader(WorkspaceGuard(devops_repo, AccessPolicy()), audit)


def llm_json(**overrides) -> str:
    data = {
        "summary": "Several risky settings.",
        "findings": [
            {"file": "Dockerfile", "line": 5, "severity": "minor", "category": "reliability",
             "title": "no healthcheck", "explanation": "", "suggestion": "add HEALTHCHECK"},
            {"file": "k8s/deploy.yml", "line": 1, "severity": "critical", "category": "security",
             "title": "hallucinated", "explanation": "", "suggestion": ""},
        ],
    }
    data.update(overrides)
    return json.dumps(data)


def make_agent(reader, audit, answer: str | None = None, max_chars: int = 60_000):
    provider = MockProvider(lambda r: answer) if answer is not None else MockProvider()
    return DevOpsAgent("ops", reader, LLMService(provider, audit), audit, max_chars), provider


def test_static_only_works_without_real_model(ops_reader, audit):
    agent, provider = make_agent(ops_reader, audit)
    result = agent.review(DevOpsReviewRequest(use_llm=False))

    assert sorted(result.files_reviewed) == [".github/workflows/ci.yml", "Dockerfile", "docker-compose.yml"]
    assert result.llm_used is False and result.provider is None and provider.calls == []
    assert result.static_findings == len(result.findings) > 0
    assert result.findings[0].severity == "critical"  # sorted most severe first
    assert "critical or major" in result.summary


def test_llm_review_merges_and_grounds(ops_reader, audit):
    agent, provider = make_agent(ops_reader, audit, llm_json())
    result = agent.review(DevOpsReviewRequest(paths=["Dockerfile"], focus="security"))

    assert result.llm_used is True and result.provider == "mock"
    assert result.dropped_findings == 1
    assert "no healthcheck" in titles(result.findings)
    assert result.static_findings == 5 and len(result.findings) == 6
    assert result.summary == "Several risky settings."
    prompt = provider.calls[-1].prompt
    assert '<file path="Dockerfile">' in prompt and "<static_findings>" in prompt
    assert "Container runs as root" in prompt and "Focus especially on: security" in prompt


def test_rejects_non_devops_and_secret_paths_before_llm(ops_reader, audit):
    agent, provider = make_agent(ops_reader, audit, llm_json())
    for path in ["app.py", ".env", "node_modules/x/Dockerfile"]:
        with pytest.raises(WorkspaceError):
            agent.review(DevOpsReviewRequest(paths=[path]))
    assert provider.calls == []


def test_no_devops_files(reader, audit):
    agent, _ = make_agent(reader, audit, llm_json())
    with pytest.raises(WorkspaceError, match="no Dockerfile"):
        agent.review(DevOpsReviewRequest())


def test_needs_real_model_for_llm(ops_reader, audit):
    agent, _ = make_agent(ops_reader, audit)
    with pytest.raises(LLMUnavailableError):
        agent.review(DevOpsReviewRequest())


@pytest.mark.parametrize("answer", ["not json", json.dumps({"findings": [{"file": "Dockerfile"}]})])
def test_bad_model_output(ops_reader, audit, answer):
    agent, _ = make_agent(ops_reader, audit, answer)
    with pytest.raises(LLMResponseError):
        agent.review(DevOpsReviewRequest(paths=["Dockerfile"]))


# ---------- API + orchestrator ----------


def scripted(request) -> str:
    if request.system.startswith("You are the Orchestrator"):
        return json.dumps({"action": "devops_review", "reason": "ci config",
                           "params": {"paths": ["Dockerfile"], "focus": "security"}, "message": ""})
    return llm_json()


@pytest.fixture
def client(devops_repo: Path, tmp_path: Path):
    settings = Settings(_env_file=None, workspace_roots=[devops_repo],
                        audit_log_path=tmp_path / "logs" / "a.jsonl", approvals_db_path=tmp_path / "data" / "a.db")
    app = create_app(settings)
    app.state.llm.provider = MockProvider(scripted)
    return TestClient(app), devops_repo.name


def test_api_devops_review(client):
    c, ws = client
    r = c.post(f"/workspaces/{ws}/agents/devops/review", json={"use_llm": False})
    assert r.status_code == 200, r.text
    assert r.json()["static_findings"] > 0
    assert c.post(f"/workspaces/{ws}/agents/devops/review", json={"paths": ["app.py"]}).status_code == 400
    assert c.post("/workspaces/nope/agents/devops/review", json={}).status_code == 404


def test_api_orchestrator_routes_to_devops(client):
    c, ws = client
    r = c.post(f"/workspaces/{ws}/agents/orchestrate", json={"request": "is my Dockerfile safe?", "dispatch": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["action"] == "devops_review" and body["endpoint"].endswith("/agents/devops/review")
    assert body["result"]["files_reviewed"] == ["Dockerfile"] and body["result"]["llm_used"] is True

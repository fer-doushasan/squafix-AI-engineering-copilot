"""AI Orchestrator tests with a scripted MockProvider (no real model)."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from squafix.agents import DevReviewRequest, OrchestrateRequest, Orchestrator
from squafix.agents.orchestrator import ground_params
from squafix.core.config import Settings
from squafix.execution import TestRunIn
from squafix.llm import LLMResponseError, LLMService, LLMUnavailableError, MockProvider
from squafix.main import create_app


def route_json(action: str, params: dict | None = None, message: str = "") -> str:
    return json.dumps({"action": action, "reason": "because", "params": params or {}, "message": message})


def make(reader, audit, answer: str, handlers=None):
    provider = MockProvider(lambda r: answer)
    return Orchestrator("repo", reader, LLMService(provider, audit), audit, handlers), provider


FILES = {"src/app.py", "README.md"}
FOLDERS = {"src"}


# ---------- ground_params ----------


def test_ground_params_drops_unknown_paths_and_params():
    params, dropped = ground_params(
        "dev_review",
        {"paths": ["./src/app.py", "src/app.py", "src/ghost.py", ".env"], "focus": "bugs", "evil": 1},
        FILES, FOLDERS,
    )
    assert params == {"paths": ["src/app.py"], "focus": "bugs"}
    assert dropped == ["src/ghost.py", ".env"]


def test_ground_params_folders_only_for_test_run():
    params, dropped = ground_params("dev_review", {"paths": ["src/"]}, FILES, FOLDERS)
    assert params["paths"] == [] and dropped == ["src/"]
    params, dropped = ground_params("test_run", {"paths": ["src/"], "requested_by": "admin"}, FILES, FOLDERS)
    assert params == {"paths": ["src"], "requested_by": "orchestrator"} and dropped == []


def test_ground_params_accepts_single_string_path():
    params, _ = ground_params("ask", {"question": "what?", "paths": "README.md"}, FILES, FOLDERS)
    assert params["paths"] == ["README.md"]


# ---------- route ----------


def test_plan_only_does_not_dispatch(reader, audit):
    called = []
    orch, provider = make(reader, audit, route_json("dev_review", {"paths": ["src/app.py"], "focus": "security"}),
                          {"dev_review": lambda req: called.append(req)})
    result = orch.route(OrchestrateRequest(request="review app.py for security"))

    assert result.action == "dev_review" and result.dispatched is False and result.result is None
    assert result.params == {"paths": ["src/app.py"], "focus": "security"}
    assert result.endpoint == "POST /workspaces/repo/agents/dev/review"
    assert called == [] and len(provider.calls) == 1
    prompt = provider.calls[0].prompt
    assert "src/app.py" in prompt and "<request>\nreview app.py for security\n</request>" in prompt
    assert ".env\n" not in prompt and "server.pem" not in prompt and "node_modules" not in prompt


def test_dispatch_calls_handler_with_validated_model(reader, audit):
    seen: list[BaseModel] = []

    class Out(BaseModel):
        ok: bool = True

    def handler(req: BaseModel) -> BaseModel:
        seen.append(req)
        return Out()

    orch, _ = make(reader, audit, route_json("dev_review", {"paths": ["src/app.py"]}), {"dev_review": handler})
    result = orch.route(OrchestrateRequest(request="review it", dispatch=True))

    assert result.dispatched is True and result.result == {"ok": True}
    assert isinstance(seen[0], DevReviewRequest) and seen[0].paths == ["src/app.py"]


def test_hallucinated_paths_become_clarify(reader, audit):
    called = []
    orch, _ = make(reader, audit, route_json("dev_review", {"paths": ["src/ghost.py"]}),
                   {"dev_review": lambda req: called.append(req)})
    result = orch.route(OrchestrateRequest(request="review ghost", dispatch=True))

    assert result.action == "clarify" and result.dropped_paths == ["src/ghost.py"]
    assert "dev_review" in result.message and called == [] and result.dispatched is False


def test_clarify_from_model(reader, audit):
    orch, _ = make(reader, audit, route_json("clarify", message="Which module?"))
    result = orch.route(OrchestrateRequest(request="do the thing"))
    assert result.action == "clarify" and result.message == "Which module?" and result.endpoint is None


def test_test_run_params_are_validated(reader, audit):
    seen: list[BaseModel] = []
    orch, _ = make(reader, audit, route_json("test_run", {"paths": ["src"], "keyword": "login and not slow"}),
                   {"test_run": lambda req: seen.append(req) or req})
    result = orch.route(OrchestrateRequest(request="run tests", dispatch=True))
    assert isinstance(seen[0], TestRunIn) and seen[0].requested_by == "orchestrator"
    assert result.params["keyword"] == "login and not slow"


def test_unsafe_test_run_expression_becomes_clarify(reader, audit):
    orch, _ = make(reader, audit, route_json("test_run", {"keyword": "x; rm -rf /"}))
    result = orch.route(OrchestrateRequest(request="run tests"))
    assert result.action == "clarify"


@pytest.mark.parametrize("answer", ["not json", route_json("delete_repo"), json.dumps({"reason": "x"})])
def test_bad_model_output(reader, audit, answer):
    orch, _ = make(reader, audit, answer)
    with pytest.raises(LLMResponseError):
        orch.route(OrchestrateRequest(request="hello there"))


def test_needs_real_model(reader, audit):
    orch = Orchestrator("repo", reader, LLMService(MockProvider(), audit), audit)
    with pytest.raises(LLMUnavailableError):
        orch.route(OrchestrateRequest(request="hello there"))


def test_audit_never_contains_request_text(reader, audit, tmp_path):
    orch, _ = make(reader, audit, route_json("clarify", message="?"))
    orch.route(OrchestrateRequest(request="SECRET-REQUEST-TEXT"))
    log = (tmp_path / "logs" / "audit.jsonl").read_text()
    assert "agent.orchestrator.route" in log and "SECRET-REQUEST-TEXT" not in log


# ---------- API ----------


def scripted(request) -> str:
    if request.system.startswith("You are the Orchestrator"):
        text = request.prompt
        if "please review" in text:
            return route_json("dev_review", {"paths": ["src/app.py"]})
        return route_json("test_run", {"paths": ["src"]})
    return json.dumps({"summary": "fine", "findings": []})  # Dev Agent answer


@pytest.fixture
def client(sample_repo: Path, tmp_path: Path):
    settings = Settings(_env_file=None, workspace_roots=[sample_repo],
                        audit_log_path=tmp_path / "logs" / "a.jsonl", approvals_db_path=tmp_path / "data" / "a.db")
    app = create_app(settings)
    app.state.llm.provider = MockProvider(scripted)
    return TestClient(app), sample_repo.name


def test_api_plan_only(client):
    c, ws = client
    r = c.post(f"/workspaces/{ws}/agents/orchestrate", json={"request": "please review app"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["action"] == "dev_review" and body["dispatched"] is False
    assert c.get("/approvals").json() == []


def test_api_dispatch_dev_review(client):
    c, ws = client
    r = c.post(f"/workspaces/{ws}/agents/orchestrate", json={"request": "please review app", "dispatch": True})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["summary"] == "fine"


def test_api_dispatch_test_run_only_proposes(client):
    c, ws = client
    r = c.post(f"/workspaces/{ws}/agents/orchestrate", json={"request": "run the tests", "dispatch": True})
    assert r.status_code == 200, r.text
    approval = r.json()["result"]["approval"]
    assert approval["status"] == "pending" and approval["requested_by"] == "orchestrator"
    assert approval["action"]["kind"] == "tests.run"
    assert c.get("/tests/reports/" + approval["id"]).status_code == 404  # nothing was run


def test_api_errors(client):
    c, ws = client
    assert c.post(f"/workspaces/{ws}/agents/orchestrate", json={"request": "x"}).status_code == 422
    assert c.post("/workspaces/nope/agents/orchestrate", json={"request": "hello"}).status_code == 404


# ---------- direct agent choice (no routing LLM call) ----------

from squafix.agents.orchestrator import direct_route, mentioned_paths  # noqa: E402

TREE = {"app/math_utils.py", "app/__init__.py", "README.md", "Dockerfile",
        "tests/test_math_utils.py", ".github/workflows/ci.yml"}
DIRS = {"app", "tests", ".github", ".github/workflows"}


@pytest.mark.parametrize("text,expected", [
    ("review math_utils please", ["app/math_utils.py"]),
    ("check app/math_utils.py", ["app/math_utils.py"]),
    ("is my Dockerfile safe?", ["Dockerfile"]),
    ("update readme.md", ["README.md"]),
    ("look at ci.yml", [".github/workflows/ci.yml"]),
    ("mathutils", []),
    ("the __init__ file", []),  # dunder stems are too generic to match
    ("secrets in .env", []),  # only paths from the guarded tree can ever match
])
def test_mentioned_paths(text, expected):
    assert mentioned_paths(text, TREE) == expected


def test_mentioned_paths_folders_only_on_their_own():
    assert mentioned_paths("run tests", TREE, DIRS) == ["tests"]
    assert mentioned_paths("check app/math_utils.py", TREE, DIRS) == ["app/math_utils.py"]


def test_direct_route_shapes():
    route, extra = direct_route("dev_review", "review math_utils", TREE, DIRS)
    assert route.action == "dev_review" and route.params["paths"] == ["app/math_utils.py"] and extra == {}
    route, extra = direct_route("devops_static", "check the Dockerfile and math_utils", TREE, DIRS)
    assert route.action == "devops_review" and route.params["paths"] == ["Dockerfile"]
    assert extra == {"use_llm": False}
    route, _ = direct_route("qa_test_plan", "write tests for math_utils", TREE, DIRS)
    assert route.params["target_paths"] == ["app/math_utils.py"] and route.params["propose_file"] is True
    route, _ = direct_route("test_run", "run tests", TREE, DIRS)
    assert route.params["paths"] == ["tests"]
    route, _ = direct_route("test_run", "run everything", TREE, DIRS)
    assert route.params["paths"] == []


def test_direct_action_skips_routing_call(reader, audit):
    seen: list[BaseModel] = []
    orch, provider = make(reader, audit, "routing must not be called",
                          {"dev_review": lambda req: seen.append(req) or req})
    result = orch.route(OrchestrateRequest(request="review src/app.py", action="dev_review", dispatch=True))

    assert provider.calls == []  # the handler's own agent would make its call; routing made none
    assert result.action == "dev_review" and result.provider == "none" and result.dispatched is True
    assert isinstance(seen[0], DevReviewRequest) and seen[0].paths == ["src/app.py"]


def test_direct_action_without_file_asks_for_one(reader, audit):
    orch, provider = make(reader, audit, "unused")
    result = orch.route(OrchestrateRequest(request="review my code", action="dev_review", dispatch=True))
    assert result.action == "clarify" and "Name the file" in result.message and provider.calls == []


def test_direct_action_works_with_default_mock(reader, audit):
    # no routing call, so the default mock is fine when the agent itself needs no model
    orch = Orchestrator("repo", reader, LLMService(MockProvider(), audit), audit,
                        {"test_run": lambda req: req})
    result = orch.route(OrchestrateRequest(request="run the src tests", action="test_run", dispatch=True))
    assert result.action == "test_run" and result.params["paths"] == ["src"]


def test_model_cannot_turn_off_llm_but_code_can(reader, audit):
    # use_llm is not an allowed model param; only devops_static (code) sets it
    params, _ = ground_params("devops_review", {"use_llm": False, "paths": []}, FILES, FOLDERS)
    assert "use_llm" not in params


def test_api_direct_devops_static_makes_no_llm_call(client):
    c, ws = client
    provider = c.app.state.llm.provider
    before = len(provider.calls)
    r = c.post(f"/workspaces/{ws}/agents/orchestrate",
               json={"request": "check docker files", "action": "devops_static", "dispatch": True})
    # sample repo has no Docker/CI files: the agent explains that (400), still without any LLM call
    assert r.status_code == 400 and "no Dockerfile" in r.json()["detail"]
    assert len(provider.calls) == before
    assert c.post(f"/workspaces/{ws}/agents/orchestrate",
                  json={"request": "hello", "action": "delete_repo"}).status_code == 422


def test_big_repo_paths_beyond_prompt_tree_still_match(tmp_path, audit):
    from squafix.workspace import AccessPolicy, WorkspaceGuard, WorkspaceReader

    repo = tmp_path / "big"
    (repo / "aaa").mkdir(parents=True)
    for i in range(450):  # pushes app/ past the 400 entries shown to the model
        (repo / "aaa" / f"f{i:03}.txt").write_text("x\n")
    (repo / "app" / "Http").mkdir(parents=True)
    (repo / "app" / "Http" / "PaymentController.php").write_text("<?php\n")
    (repo / "vendor" / "lib").mkdir(parents=True)
    (repo / "vendor" / "lib" / "PaymentController.php").write_text("<?php\n")
    reader = WorkspaceReader(WorkspaceGuard(repo, AccessPolicy()), audit)

    orch, provider = make(reader, audit, "unused")
    result = orch.route(OrchestrateRequest(request="review PaymentController", action="dev_review"))
    assert result.params["paths"] == ["app/Http/PaymentController.php"]  # vendor/ is ignored
    assert provider.calls == []

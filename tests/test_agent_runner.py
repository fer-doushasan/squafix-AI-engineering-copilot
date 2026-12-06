"""Agent mode (multi-step runner) tests with a scripted MockProvider (no real model)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from squafix.agents import AgentRunner, AgentRunRequest
from squafix.core.config import Settings
from squafix.execution import TestRunIn
from squafix.llm import LLMService, LLMTimeoutError, LLMUnavailableError, MockProvider
from squafix.main import create_app


def step(tool: str, thought: str = "t", **args) -> str:
    return json.dumps({"thought": thought, "tool": tool, "args": args})


class Script:
    """Returns the scripted answers in order; raises if the agent asks for more."""

    def __init__(self, *answers):
        self.answers = list(answers)

    def __call__(self, request):
        if not self.answers:
            raise AssertionError("agent made more calls than scripted")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def fake_write_proposal(path: str, n: int):
    approval = SimpleNamespace(id=f"{n:032x}", action=SimpleNamespace(kind="file.write", target=path))
    return SimpleNamespace(approval=approval, diff=f"--- a/{path}\n+++ b/{path}\n+new line")


def make(reader, audit, *answers, max_chars: int = 60_000):
    provider = MockProvider(Script(*answers))
    writes: list[tuple[str, str, str]] = []
    runs: list[TestRunIn] = []

    def propose_write(path, content, summary):
        writes.append((path, content, summary))
        return fake_write_proposal(path, len(writes))

    def propose_tests(req):
        runs.append(req)
        approval = SimpleNamespace(id="f" * 32, action=SimpleNamespace(kind="tests.run", target=".", summary="Run pytest"))
        return SimpleNamespace(approval=approval, command=["python", "-m", "pytest"])

    runner = AgentRunner("repo", reader, LLMService(provider, audit), audit, propose_write, propose_tests, max_chars)
    return runner, provider, writes, runs


# ---------- the loop ----------


def test_full_run_search_read_propose_finish(reader, audit):
    runner, provider, writes, _ = make(
        reader, audit,
        step("search", query="hello"),
        step("read_file", path="src/app.py"),
        step("propose_change", path="src/app.py", content="print('hi')\nprint('world')", summary="greet"),
        step("finish", summary="Proposed one change to src/app.py."),
    )
    result = runner.run(AgentRunRequest(goal="change the greeting"))

    assert result.status == "finished" and result.summary == "Proposed one change to src/app.py."
    assert [s.tool for s in result.steps] == ["search", "read_file", "propose_change", "finish"]
    assert all(s.ok for s in result.steps) and result.llm_calls == 4
    assert "src/app.py:1: print('hello')" in result.steps[0].observation
    assert "    1| print('hello')" in result.steps[1].observation
    assert writes == [("src/app.py", "print('hi')\nprint('world')\n", "Agent: greet")]
    assert result.proposals[0].target == "src/app.py" and result.proposals[0].kind == "file.write"
    assert result.steps[2].args["content"] == "<26 chars>"  # contents are not echoed in the trace
    # the model sees earlier results in later prompts
    assert "print('hello')" in provider.calls[2].prompt and "This is step 3 of 6" in provider.calls[2].prompt


def test_secrets_stay_hidden(reader, audit):
    runner, provider, _, _ = make(
        reader, audit,
        step("read_file", path=".env"),
        step("search", query="API_KEY"),
        step("finish", summary="done"),
    )
    result = runner.run(AgentRunRequest(goal="find the api key"))

    assert result.status == "finished"
    assert result.steps[0].ok is False and result.steps[0].observation.startswith("ERROR")
    assert ".env.example:1: API_KEY=" in result.steps[1].observation  # templates are allowed
    for call in provider.calls:
        assert "super-secret-value" not in call.prompt


def test_max_steps_and_last_step_hint(reader, audit):
    runner, provider, _, _ = make(reader, audit, step("list_dir", path="."), step("list_dir", path="src"))
    result = runner.run(AgentRunRequest(goal="explore", max_steps=2))
    assert result.status == "max_steps" and len(result.steps) == 2
    assert "LAST step" in provider.calls[-1].prompt and "LAST step" not in provider.calls[0].prompt


def test_repeated_call_stops(reader, audit):
    runner, _, _, _ = make(reader, audit, step("list_dir", path="src"), step("list_dir", path="src"))
    result = runner.run(AgentRunRequest(goal="explore"))
    assert result.status == "stopped" and "repeated" in result.summary and result.llm_calls == 2


def test_invalid_answers_stop_after_three(reader, audit):
    runner, _, _, _ = make(reader, audit, "not json", step("delete_repo"), json.dumps({"thought": "x"}))
    result = runner.run(AgentRunRequest(goal="anything"))
    assert result.status == "stopped" and "invalid answers" in result.summary
    assert [s.tool for s in result.steps] == ["(invalid)"] * 3


def test_bad_args_are_shown_to_the_model_and_it_recovers(reader, audit):
    runner, provider, _, _ = make(reader, audit, step("read_file"), step("finish", summary="ok"))
    result = runner.run(AgentRunRequest(goal="read a file"))
    assert result.status == "finished" and result.steps[0].ok is False
    assert "invalid args for read_file" in result.steps[0].observation
    assert "invalid args for read_file" in provider.calls[1].prompt


def test_three_failed_tools_in_a_row_stop(reader, audit):
    runner, _, _, _ = make(reader, audit, step("read_file", path="a.py"), step("read_file", path="b.py"),
                           step("read_file", path="c.py"))
    result = runner.run(AgentRunRequest(goal="read a file"))
    assert result.status == "stopped" and "three failed tool calls" in result.summary


def test_proposal_limit(reader, audit):
    answers = [step("propose_change", path=f"src/f{i}.py", content="x", summary=f"s{i}") for i in range(4)]
    runner, _, writes, _ = make(reader, audit, *answers, step("finish", summary="done"))
    result = runner.run(AgentRunRequest(goal="many changes"))
    assert len(writes) == 3 and len(result.proposals) == 3
    assert result.steps[3].ok is False and "proposal limit" in result.steps[3].observation


def test_propose_test_run(reader, audit):
    runner, _, _, runs = make(reader, audit, step("propose_test_run", paths=["src"], keyword="smoke"),
                              step("finish", summary="done"))
    result = runner.run(AgentRunRequest(goal="run tests"))
    assert runs[0].paths == ["src"] and runs[0].keyword == "smoke" and runs[0].requested_by == "agent"
    assert result.proposals[0].kind == "tests.run"


def test_unsafe_test_keyword_is_refused(reader, audit):
    runner, _, _, runs = make(reader, audit, step("propose_test_run", keyword="x; rm -rf /"),
                              step("finish", summary="done"))
    result = runner.run(AgentRunRequest(goal="run tests"))
    assert runs == [] and result.steps[0].ok is False


def test_devops_check_tool(reader, audit, sample_repo):
    (sample_repo / "Dockerfile").write_text("FROM python:latest\n")
    runner, _, _, _ = make(reader, audit, step("devops_check"), step("devops_check", paths=["src/app.py"]),
                           step("finish", summary="done"))
    result = runner.run(AgentRunRequest(goal="check docker"))
    assert "Container runs as root" in result.steps[0].observation
    assert result.steps[1].ok is False


def test_needs_real_model(reader, audit):
    runner = AgentRunner("repo", reader, LLMService(MockProvider(), audit), audit,
                         lambda *a: None, lambda r: None, 60_000)
    with pytest.raises(LLMUnavailableError):
        runner.run(AgentRunRequest(goal="anything"))


def test_llm_error_first_step_raises_later_step_stops(reader, audit):
    runner, _, _, _ = make(reader, audit, LLMTimeoutError("slow"))
    with pytest.raises(LLMTimeoutError):
        runner.run(AgentRunRequest(goal="anything"))
    runner, _, _, _ = make(reader, audit, step("list_dir"), LLMTimeoutError("slow"))
    result = runner.run(AgentRunRequest(goal="anything"))
    assert result.status == "stopped" and "LLMTimeoutError" in result.summary and len(result.steps) == 1


def test_old_observations_are_shortened_to_fit(reader, audit, sample_repo):
    # fixture caps files at 1,000 bytes; ~70 short lines fit, numbered they are ~1,100 chars
    (sample_repo / "src" / "big.py").write_text("\n".join(f"v{i:02} = {i}" for i in range(70)) + "\n")
    runner, provider, _, _ = make(reader, audit, step("read_file", path="src/big.py"),
                                  step("read_file", path="src/big.py", start_line=2),
                                  step("finish", summary="done"), max_chars=1_800)
    runner.run(AgentRunRequest(goal="read big file"))
    first, latest = provider.calls[1].prompt, provider.calls[2].prompt
    assert "result (shortened)" not in first and "    1| v00 = 0" in first   # one result fits whole
    assert latest.count("result (shortened)") == 1                         # the oldest one is cut
    assert "   70| v69 = 69" in latest                                      # the newest stays whole
    assert len(latest) < 2_200


def test_audit_has_tools_not_contents(reader, audit, tmp_path):
    runner, _, _, _ = make(reader, audit, step("read_file", path="src/app.py"), step("finish", summary="done"))
    runner.run(AgentRunRequest(goal="SECRET-GOAL-TEXT"))
    log = (tmp_path / "logs" / "audit.jsonl").read_text()
    assert "agent.run.step" in log and "tool=read_file" in log and '"agent.run"' in log
    assert "SECRET-GOAL-TEXT" not in log and "print('hello')" not in log


# ---------- API ----------


@pytest.fixture
def client(sample_repo: Path, tmp_path: Path):
    settings = Settings(_env_file=None, workspace_roots=[sample_repo],
                        audit_log_path=tmp_path / "logs" / "a.jsonl", approvals_db_path=tmp_path / "data" / "a.db",
                        backup_dir=tmp_path / "backups")
    app = create_app(settings)
    app.state.llm.provider = MockProvider(Script(
        step("read_file", path="src/app.py"),
        step("propose_change", path="src/app.py", content="print('hi')\n", summary="greet"),
        step("finish", summary="One change proposed."),
    ))
    return TestClient(app), sample_repo


def test_api_run_creates_pending_approval_only(client):
    c, repo = client
    r = c.post(f"/workspaces/{repo.name}/agents/run", json={"goal": "change the greeting", "max_steps": 4})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "finished" and len(body["proposals"]) == 1
    approval = c.get(f"/approvals/{body['proposals'][0]['approval_id']}").json()
    assert approval["status"] == "pending" and approval["requested_by"] == "agent"
    assert (repo / "src" / "app.py").read_text() == "print('hello')\nprint('world')\n"  # nothing written


def test_api_validation(client):
    c, repo = client
    assert c.post(f"/workspaces/{repo.name}/agents/run", json={"goal": "x"}).status_code == 422
    assert c.post(f"/workspaces/{repo.name}/agents/run", json={"goal": "hello", "max_steps": 13}).status_code == 422
    assert c.post("/workspaces/nope/agents/run", json={"goal": "hello"}).status_code == 404

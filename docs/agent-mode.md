# Agent mode (M10): design

## Goal

Today every SQUAFIX agent is a fixed workflow: SQUAFIX reads the files, makes **one** LLM
call, and shows the result. Agent mode lets the model work in **several steps** towards a
goal ("find why login fails and propose a fix"): it decides what to look at next, reads
and searches files, runs free checks, and ends with proposals for a human to approve.

It keeps SQUAFIX's core rule: **the model never changes anything itself.** Every write and
every test run is still a pending approval that a human approves and applies.

## The loop

```
goal ──► [plan step] ──► tool ──► observation ──► [plan step] ──► … ──► finish
             ▲  1 LLM call per step                    │
             └──────────── history (trimmed) ◄─────────┘
```

Each step is one LLM call. The model sees the goal, the workspace file tree and the
history of earlier steps (its own short notes, the tools it called and what they
returned), and must answer with exactly one JSON object:

```json
{"thought": "<one or two sentences>", "tool": "<name>", "args": {...}}
```

SQUAFIX validates the tool name and its arguments, runs the tool through the existing
safe layers, appends the result to the history, and asks for the next step.

## Tools (a closed set)

| Tool | What it does | Changes anything? | LLM calls |
|---|---|---|---|
| `list_dir` | list a folder (guarded) | no | 0 |
| `read_file` | read one file with line numbers (guarded; secrets refused) | no | 0 |
| `search` | find text in workspace files (guarded, one audit event) | no | 0 |
| `devops_check` | DevOps static checks on Docker/CI files | no | 0 |
| `propose_change` | propose a complete new file content → **pending approval** + diff | no (proposal) | 0 |
| `propose_test_run` | propose a pytest run → **pending EXECUTE approval** | no (proposal) | 0 |
| `finish` | stop with a summary for the human | no | 0 |

There is no tool to approve, apply, run a shell command, use the network, or read outside
the workspace. Those actions do not exist for the model, so a prompt injection inside a
repository file cannot reach them.

## Limits (all enforced in code, not in the prompt)

- **Steps:** `max_steps` per run, default 6, at most 12. Each step is one LLM call and counts
  toward the existing daily LLM limit, so a run can never exceed it.
- **Proposals:** at most 3 pending approvals per run.
- **Context:** every observation is trimmed (file reads, search results); the history sent
  to the model is capped and old observations are shortened first.
- **Loops:** the same tool with the same arguments twice in a row ends the run.
- **Errors:** a bad tool call (unknown tool, invalid args, guard refusal) is returned to the
  model as an observation so it can correct itself; three in a row end the run.
- **No real model, no run:** agent mode needs `SQUAFIX_LLM_PROVIDER=claude_code`.

## Result

`POST /workspaces/{id}/agents/run` with `{"goal": "...", "max_steps": 6}` returns:

- `status`: `finished` (model called finish), `max_steps`, `stopped` (loop / errors)
- `summary`: the model's final summary (or why the run stopped)
- `steps`: the trace — for each step the thought, tool, arguments and a short observation
- `proposals`: the pending approvals created (id, kind, target, summary)
- `llm_calls`, `duration_ms`

The audit log records each step's tool name and outcome, never file contents or the goal.

## Dashboard

The "Ask SQUAFIX" panel gets an **Agent** button. The reply shows the steps as a list
(thought → tool → observation) and a **Review** button for every proposal, which opens the
normal approval view with the diff or command.

## Not in this version

- Streaming steps to the browser while the run is going (the request waits until the end).
- Calling the other agents (QA/Dev/DevOps-with-LLM) as tools; the model reads files and
  writes proposals itself instead, which keeps one LLM call per step.
- Resuming a run after a human approves a proposal.

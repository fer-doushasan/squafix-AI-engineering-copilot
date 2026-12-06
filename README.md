# SQUAFIX

**AI-Powered Engineering Copilot** — Build. Test. Deploy. Evolve.

Status: **M9 — DevOps Agent**: reviews Dockerfiles, compose files and GitHub workflows, on top of
the AI Orchestrator (M8) that routes plain-language requests to the agents, the Dev Agent's
read-only code review (M7), the dashboard (M6), test-report history and AI failure analysis (M5.2), approved test runs (M5.1), the QA agent (M5), the LLM
layer (M4), approved writes (M3.1), approvals (M3), the read-only API (M2) and the safety
layer (M1). See [Roadmap](#roadmap) for what is next.

## Setup (WSL2 / Linux)

```bash
cd ~/projects/squafix
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

## Dashboard

Open **http://127.0.0.1:8000/** (redirects to `/ui/`) after starting the server: workspace
summary, approvals by status, diff / exact-command review, approve / reject / apply, test-run
proposals and test reports. Plain HTML/CSS/JS served by FastAPI (no build step). Repository data
is rendered only via `textContent` (never `innerHTML`), and every response carries a strict
Content-Security-Policy (no inline scripts), `X-Frame-Options: DENY` and `nosniff`.

## Run

```bash
uvicorn squafix.main:app --reload
# open http://127.0.0.1:8000/health  or  http://127.0.0.1:8000/docs
```

## Test

```bash
pytest
```

CI (`.github/workflows/ci.yml`) runs on every push and pull request: the test suite on
Python 3.12 with the mock LLM (no model calls, no secrets), then
`scripts/devops_self_check.py`, which applies the DevOps Agent's static rules to this
repository's own workflow and container files and fails on critical or major findings.
The workflow uses a read-only token and actions pinned to commit SHAs.

## API (M2, read-only)

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Liveness check |
| GET | `/workspaces` | Approved workspaces and their ids |
| GET | `/workspaces/{id}/files?path=.` | Visible contents of one folder |
| GET | `/workspaces/{id}/file?path=src/app.py` | Text content of one file |
| GET | `/workspaces/{id}/summary` | Languages, tooling, sizes (file names only) |

Errors return `{"error": "<Type>", "detail": "..."}` with status
`403` (denied / not approved), `404` (not found), `413` (too large),
`415` (binary / not UTF-8), `400` (other). There are no write endpoints (`405`).

## Approvals (M3)

Every action has a permission level: `read` (always allowed), `write` and
`execute` (need your approval).

| Method | Path | Description |
|---|---|---|
| POST | `/approvals` | Propose a write/execute action → `pending` |
| GET | `/approvals?status=pending` | What is waiting for you (newest first) |
| GET | `/approvals/{id}` | One request |
| POST | `/approvals/{id}/approve` | Approve (optional `{"note": "..."}`) |
| POST | `/approvals/{id}/reject` | Reject |

Lifecycle: `pending → approved → consumed`, or `pending → rejected`;
`pending`/`approved` become `expired` after `SQUAFIX_APPROVAL_TTL_MINUTES`.

Rules enforced by `ApprovalService.authorize()` (used by the file writer and test runner):
an approval is **single-use**, must be **approved and unexpired**, and the action
must match the approved one exactly (SHA-256 fingerprint). Approving by itself
executes nothing. Requests are stored in SQLite (`data/`), every step is audited.

> Set `SQUAFIX_API_TOKEN` (see [API authentication](#api-authentication)) and run on `127.0.0.1`.

## Approved file writes (M3.1)

| Method | Path | Description |
|---|---|---|
| POST | `/workspaces/{id}/changes` | Propose `{path, content, summary}` → pending approval + diff. Writes nothing. |
| GET | `/approvals/{id}/diff` | Diff between the file *now* and the proposed content |
| POST | `/approvals/{id}/apply` | Perform an **approved** write (single use) |

`apply` refuses (and changes nothing) when the approval is pending, rejected, expired or
already used (`409`/`410`), or when the file changed after it was proposed (`409 StaleFileError`).
Writes go through the same guard as reads (no secrets, `.git`, symlinks, or paths outside the
workspace; parent folder must exist), keep the original file mode, are atomic
(temp file + `os.replace`), and back up the old version to `SQUAFIX_BACKUP_DIR/<approval-id>/`.

## LLM & Ask (M4)

| Method | Path | Description |
|---|---|---|
| POST | `/workspaces/{id}/ask` | `{question, paths?}` → answer. Read-only. |
| GET | `/llm/status` | Active provider and today's call count / limit |

Providers (`SQUAFIX_LLM_PROVIDER`):

- `mock` (default) — no real model, free, deterministic; used by all tests.
- `claude_code` — runs your local Claude Code CLI (`claude -p`) under your Claude
  subscription login. Personal/local use only; calls count toward your plan's
  usage limits. Locked down to **text only**: `--tools ""` (no file or shell tools),
  `--strict-mcp-config`, `--disable-slash-commands`, `--permission-mode dontAsk`,
  `--no-session-persistence`, an empty temp working directory, prompt via stdin,
  and `ANTHROPIC_API_KEY` removed from its environment.

SQUAFIX builds the context itself (repo summary, file tree, README, requested files)
through the workspace guard, so secret and ignored files are never sent. Each real call
is limited by `SQUAFIX_LLM_DAILY_CALL_LIMIT` (`429` when reached) and audited by size
and duration only — never prompt or answer text. Errors: `503` CLI missing / not
logged in, `504` timeout, `502` bad provider response.

## QA Agent (M5)

`POST /workspaces/{id}/agents/qa/test-plan`

```json
{"requirement": "Checkout applies a percentage discount.",
 "target_paths": ["app/discount.py"],
 "test_path": "tests/test_discount.py",
 "propose_file": true}
```

Returns test **scenarios** (positive / negative / edge / security / regression, with
priority) and, unless `propose_file` is false, a **pending approval** for a pytest file
plus its diff. Nothing is written and no test is run. Then:
`POST /approvals/{id}/approve` → `POST /approvals/{id}/apply`.

Guard rails: target files are read through the workspace guard (secrets → `403`) and
all checks run before the LLM call; the agent may only write files named `test_*.py`
or `*_test.py`, whose folder must already exist; the generated code is **parsed, never
executed**, and a static check (`code_check`) reports syntax errors (not proposed) and
risky code such as `subprocess`, network libraries, `eval`/`exec`, file deletion, or
`open(..., "w")` (proposed, with warnings for the reviewer). Needs a real model
(`SQUAFIX_LLM_PROVIDER=claude_code`); with the default mock it returns `503`.

## Dev Agent (M7)

`POST /workspaces/{id}/agents/dev/review`

```json
{"paths": ["app/discount.py", "app/cart.py"], "focus": "security"}
```

A **read-only** code review (1 LLM call, up to 10 files): a short `summary` plus
`findings` (`file`, `line`, `severity` critical/major/minor/info, `category`,
`title`, `explanation`, `suggestion`), sorted most severe first. Files are read through
the workspace guard before the call (secrets → `403`) and sent with line numbers.
Findings about files the model was not shown are dropped (`dropped_findings`), and
impossible line numbers are cleared. Nothing is changed. To apply a fix, propose it via
`POST /workspaces/{id}/changes` and approve it.

## AI Orchestrator (M8)

`POST /workspaces/{id}/agents/orchestrate`

```json
{"request": "check math_utils for bugs and edge cases", "dispatch": false}
```

Routes a plain-language request to **one** fixed action: `ask`, `qa_test_plan`,
`dev_review`, `devops_review` or `test_run`, or answers `clarify` with a question when the request is
unclear or fits none. One LLM call sees the workspace file tree (through the guard, so
secrets and ignored files are never listed) and the request, and must return JSON.

The response gives `action`, `reason`, validated `params`, and the `endpoint` that performs
the action. With `dispatch: false` (default) nothing else happens. With `dispatch: true`
the chosen agent runs too and returns its normal response in `result`. Agents only
propose, so a test file or a test run becomes a **pending** approval
(`requested_by: "orchestrator"`) that still needs approve and apply.

Guard rails: the action must be one of the fixed set (anything else → `502`); only the
known parameters of that action are kept; paths not in the file tree are dropped
(`dropped_paths`); parameters are validated with the same models as the agent endpoints,
and if they fail (for example no valid files left) the answer becomes `clarify` instead of
calling the agent. The audit log records the chosen action, never the request text.

**Pick the agent yourself** (faster): add `"action"` (`ask`, `dev_review`, `qa_test_plan`,
`devops_review`, `devops_static` or `test_run`) and the routing LLM call is skipped. File
names are taken from the request by matching it against the workspace file tree (full path,
file name, or file stem as a whole word), without any model; `devops_static` runs the DevOps
static checks only, with no LLM call at all. The dashboard's "Ask SQUAFIX" panel offers these
as buttons next to **Auto**.

## Agent mode (M10)

`POST /workspaces/{id}/agents/run`

```json
{"goal": "Make add() reject non-number inputs and propose the change", "max_steps": 6}
```

Works towards a goal in **several steps** (design: [docs/agent-mode.md](docs/agent-mode.md)).
Each step is one LLM call that picks one tool from a closed set: `list_dir`, `read_file`,
`search`, `devops_check` (read-only, through the workspace guard), `propose_change`,
`propose_test_run` (create **pending** approvals only) and `finish`. There is no tool to
approve, apply, run commands or use the network.

Limits are enforced in code: `max_steps` (default 6, at most 12; every step counts toward
the daily LLM limit), at most 3 proposals per run, trimmed observations and history, a
repeated identical call stops the run, and three failed tool calls in a row stop it. Bad
tool calls are shown to the model so it can correct itself. The response has `status`
(`finished` / `max_steps` / `stopped`), `summary`, the `steps` trace, the `proposals`
created, and `llm_calls`. The audit log records each step's tool, never contents or the goal.
In the dashboard, pick **Agent (multi-step)** in "Ask SQUAFIX".

## DevOps Agent (M9)

`POST /workspaces/{id}/agents/devops/review`

```json
{"paths": ["Dockerfile", ".github/workflows/ci.yml"], "focus": "security", "use_llm": true}
```

A **read-only** review of `Dockerfile`s, `docker-compose`/`compose` files and
`.github/workflows/*.yml`. Leave `paths` empty to find them automatically (up to 10; ignored
and secret folders are never searched). Any other kind of file is refused (`400`). Nothing is
built, pulled or run.

1. **Static checks** (always, free, deterministic; `source: "static"`): unpinned base images
   and images, containers running as root, `ADD <url>`, `curl … | sh`, secrets in `ENV`/`ARG`
   or compose `environment`, `privileged: true`, `network_mode: host`, mounted
   `docker.sock`, actions not pinned to a commit SHA, `pull_request_target`, untrusted
   `github.event.*` input in expressions (script injection), `permissions: write-all` or no
   `permissions`, and secrets printed with `echo`.
2. **LLM review** (`use_llm: true`, default; 1 call): deeper issues such as healthchecks,
   layer order, caching, timeouts and concurrency. The model is told what the static checks
   already found; findings about files or lines it was not shown are dropped.

`use_llm: false` gives a static-only review that works with the default mock provider.

## Test runner (M5.1)

| Method | Path | Description |
|---|---|---|
| POST | `/workspaces/{id}/tests/runs` | `{paths?, keyword?, markers?, max_failures?, timeout_seconds?}` → exact command + pending **EXECUTE** approval. Runs nothing. |
| POST | `/approvals/{id}/apply` | Runs the approved command once and returns a report |

The command is always `<python> -m pytest -q -p no:cacheprovider --color=no --junitxml=<tmp> [args]`
— never a free-form shell command and never `shell=True`. Paths go through the workspace
guard (must exist; no secrets, ignored folders, or `-option` injection); `-k`/`-m` accept
only letters, digits, spaces and `_ - . [ ] ( )`. The run uses the workspace's `.venv`
python if present, kills the whole process group on timeout, removes secret-looking and
`SQUAFIX_*` environment variables, writes no `.pytest_cache`/`__pycache__` into the repo,
and keeps only the tail of the output. Report: `status` (`passed` / `failed` / `no_tests` /
`error` / `timeout`), counts (from JUnit XML; `xfail` counts as skipped), failing tests with
messages, and output tails.

**History & analysis (M5.2):** every report is stored in SQLite.
`GET /workspaces/{id}/tests/reports` (newest first), `GET /tests/reports/{approval_id}`,
and `POST /tests/reports/{approval_id}/analyze` — one LLM call that explains the failures
from the failure messages, output tail and the related test files (read through the guard;
suggestions only, nothing is changed). The dashboard has an "Analyze failures" button.

> Running tests executes the repository's own test and `conftest.py` code. Approve only
> commands for repositories you trust.

## Configuration

All settings use the `SQUAFIX_` prefix (see `.env.example`).

| Variable | Default | Allowed |
|---|---|---|
| `SQUAFIX_ENV` | `development` | `development`, `test`, `production` |
| `SQUAFIX_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `SQUAFIX_API_TOKEN` | unset | Bearer token for every API call (≥ 16 chars); required when `SQUAFIX_ENV=production` |
| `SQUAFIX_WORKSPACE_ROOTS` | `[]` | JSON list of absolute folder paths SQUAFIX may read |
| `SQUAFIX_MAX_FILE_BYTES` | `1000000` | Larger files are refused |
| `SQUAFIX_AUDIT_LOG_PATH` | `logs/audit.jsonl` | Append-only log of every access attempt |
| `SQUAFIX_APPROVALS_DB_PATH` | `data/squafix.db` | SQLite file for approval requests |
| `SQUAFIX_APPROVAL_TTL_MINUTES` | `30` | Minutes before an undecided/unused approval expires (1–1440) |
| `SQUAFIX_BACKUP_DIR` | `data/backups` | Backups of overwritten files (must be outside every workspace) |
| `SQUAFIX_LLM_PROVIDER` | `mock` | `mock` or `claude_code` |
| `SQUAFIX_CLAUDE_CODE_BINARY` | `claude` | Path/name of the Claude Code CLI |
| `SQUAFIX_LLM_MODEL` | unset | Optional model alias passed to `--model` (e.g. `sonnet`) |
| `SQUAFIX_LLM_TIMEOUT_SECONDS` | `120` | 5–600 |
| `SQUAFIX_LLM_DAILY_CALL_LIMIT` | `50` | Real LLM calls per UTC day (1–1000) |
| `SQUAFIX_ASK_CONTEXT_CHARS` | `60000` | Max characters of repo context per question |
| `SQUAFIX_TEST_PYTHON` | unset | Interpreter for pytest (default: workspace `.venv`, else SQUAFIX's) |
| `SQUAFIX_TEST_TIMEOUT_SECONDS` | `300` | Default test-run timeout (10–1800) |
| `SQUAFIX_TEST_OUTPUT_CHARS` | `20000` | Output tail kept per stream (1000–200000) |

## API authentication

Set `SQUAFIX_API_TOKEN` and every API call needs the header
`Authorization: Bearer <token>`; without it, or with a wrong token, the answer is `401`
(`{"error": "AuthenticationError", ...}`) and the attempt is audited (path only, never the
token). The token is compared in constant time and must be at least 16 characters:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
curl -H "Authorization: Bearer $SQUAFIX_API_TOKEN" http://127.0.0.1:8000/workspaces
```

Public without a token (no repository data): `/health` (which reports `auth_required`),
the dashboard files under `/ui/`, `/`, and the API schema (`/docs`, `/openapi.json`). The
dashboard asks for the token and keeps it in `sessionStorage` (cleared when the tab closes).

With no token set the API stays open, as before, and a warning is logged: use that only for
local development on `127.0.0.1`. `SQUAFIX_ENV=production` refuses to start without a token.

## Security model (M1)

`squafix.workspace` is the only code path that reads user files. It is read-only and:

- reads only roots listed in `SQUAFIX_WORKSPACE_ROOTS`;
- blocks `..` traversal, absolute paths outside the root, and symlinks that escape or point to secrets;
- hides `.git`, `node_modules`, virtualenvs, build/cache folders and credential folders (`.ssh`, `.aws`, ...);
- refuses secret-looking files (`.env`, `*.pem`, `*.key`, `id_rsa`, ...) — templates like `.env.example` are allowed;
- refuses binary, non-UTF-8 and oversized files;
- writes an audit event for every attempt (never file contents).

## Roadmap

Done:

- [x] M0 — project skeleton, FastAPI app, `/health`
- [x] M1 — safety layer: approved workspaces only, secret/ignored files blocked, audit log
- [x] M2 — read-only API: files, file content, repo summary
- [x] M3 — approval system (propose → approve/reject → expire), SQLite-backed
- [x] M3.1 — approved file writes: diff, stale check, backup, atomic write
- [x] M4 — LLM layer (Mock + local Claude Code CLI), daily call limit, "ask the repo"
- [x] M5 — QA Agent: test scenarios + pytest file proposal
- [x] M5.1 — approved pytest runs (fixed command, no shell, scrubbed env)
- [x] M5.2 — test-report history + AI failure analysis
- [x] M6 — dashboard UI (approvals, diffs, test runs, reports)
- [x] M7 — Dev Agent: read-only code review with grounded findings
- [x] M8 — AI Orchestrator: route a natural-language request to a fixed set of agent
      actions (ask, QA test plan, Dev review, test-run proposal); proposes only, never executes
- [x] M9 — DevOps Agent: review Dockerfile, GitHub Actions and docker-compose files (read-only)
- [x] M10 — Agent mode: multi-step runs with read-only tools and proposals only

Next:

- [x] Hardening — API token auth
- [x] Hardening — CI workflow for SQUAFIX itself
- [ ] Hardening — Docker sandbox for test runs, Codex (ChatGPT Plus) provider

Later (not before local use is solid):

- [ ] Cloud deployment (AWS) — only with explicit approval

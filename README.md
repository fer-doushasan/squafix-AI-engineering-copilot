# SQUAFIX

**AI-Powered Engineering Copilot** — Build. Test. Deploy. Evolve.

Status: **M3 — permission & approval system** on top of the M2 read-only workspace API
and the M1 safety layer.

## Setup (WSL2 / Linux)

```bash
cd ~/projects/squafix
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

## Run

```bash
uvicorn squafix.main:app --reload
# open http://127.0.0.1:8000/health  or  http://127.0.0.1:8000/docs
```

## Test

```bash
pytest
```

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

Rules enforced by `ApprovalService.authorize()` (used by future executors):
an approval is **single-use**, must be **approved and unexpired**, and the action
must match the approved one exactly (SHA-256 fingerprint). Approving by itself
executes nothing. Requests are stored in SQLite (`data/`), every step is audited.

> Local-only: the API has no login yet. Run it on `127.0.0.1` only.

## Configuration

All settings use the `SQUAFIX_` prefix (see `.env.example`).

| Variable | Default | Allowed |
|---|---|---|
| `SQUAFIX_ENV` | `development` | `development`, `test`, `production` |
| `SQUAFIX_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `SQUAFIX_WORKSPACE_ROOTS` | `[]` | JSON list of absolute folder paths SQUAFIX may read |
| `SQUAFIX_MAX_FILE_BYTES` | `1000000` | Larger files are refused |
| `SQUAFIX_AUDIT_LOG_PATH` | `logs/audit.jsonl` | Append-only log of every access attempt |
| `SQUAFIX_APPROVALS_DB_PATH` | `data/squafix.db` | SQLite file for approval requests |
| `SQUAFIX_APPROVAL_TTL_MINUTES` | `30` | Minutes before an undecided/unused approval expires (1–1440) |

## Security model (M1)

`squafix.workspace` is the only code path that reads user files. It is read-only and:

- reads only roots listed in `SQUAFIX_WORKSPACE_ROOTS`;
- blocks `..` traversal, absolute paths outside the root, and symlinks that escape or point to secrets;
- hides `.git`, `node_modules`, virtualenvs, build/cache folders and credential folders (`.ssh`, `.aws`, ...);
- refuses secret-looking files (`.env`, `*.pem`, `*.key`, `id_rsa`, ...) — templates like `.env.example` are allowed;
- refuses binary, non-UTF-8 and oversized files;
- writes an audit event for every attempt (never file contents).

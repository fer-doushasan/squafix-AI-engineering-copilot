// SQUAFIX dashboard. Plain JS, no build step.
// SECURITY RULE: repository data (diffs, paths, messages) is untrusted.
// Every value is inserted with textContent via el(); never via HTML strings.
"use strict";

const state = { workspace: null, selectedId: null };

// ---------- tiny helpers ----------

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "text") node.textContent = value;
    else if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of [].concat(children)) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

function replace(id, ...children) {
  document.getElementById(id).replaceChildren(...children);
}

// The API token lives in sessionStorage: it is cleared when the tab closes.
const TOKEN_KEY = "squafix-api-token";

function showTokenForm(message) {
  const form = document.getElementById("token-form");
  form.hidden = false;
  document.getElementById("token-input").focus();
  if (message) replace("status", message);
}

async function api(method, path, body) {
  const options = { method, headers: {} };
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) options.headers["Authorization"] = `Bearer ${token}`;
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (response.status === 401) {
    sessionStorage.removeItem(TOKEN_KEY);
    showTokenForm(token ? "API token rejected — enter it again." : "Enter the API token to continue.");
  }
  let data = null;
  try { data = await response.json(); } catch { /* empty body */ }
  if (!response.ok) {
    const detail = data && (data.detail || data.error);
    const message = typeof detail === "string" ? detail : JSON.stringify(detail);
    const error = new Error(`${response.status}: ${message || response.statusText}`);
    error.auth = response.status === 401;  // the token form already explains this one
    throw error;
  }
  return data;
}

function badge(text, extra = "") {
  return el("span", { class: `badge ${extra || text}`, text });
}

function errorBox(err) {
  return el("div", { class: "error-box", text: `⚠ ${err.message}` });
}

function kv(pairs) {
  const dl = el("dl", { class: "kv" });
  for (const [k, v] of pairs) {
    dl.append(el("dt", { text: k }), el("dd", { text: v === null || v === undefined ? "—" : String(v) }));
  }
  return dl;
}

function diffBlock(diff) {
  const pre = el("pre");
  if (!diff) { pre.textContent = "(no changes)"; return pre; }
  for (const line of diff.split("\n")) {
    let cls = "";
    if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
    else if (line.startsWith("@@")) cls = "hunk";
    pre.append(el("span", { class: cls, text: line + "\n" }));
  }
  return pre;
}

// ---------- status bar ----------

async function loadStatus() {
  try {
    const [health, llm] = await Promise.all([api("GET", "/health"), api("GET", "/llm/status")]);
    const usage = llm.daily_limit ? ` (${llm.calls_today}/${llm.daily_limit} today)` : "";
    replace("status", `${health.app} v${health.version} · ${health.env} · LLM: ${llm.provider}${usage}`);
  } catch (err) {
    if (err.auth) return;  // keep the "enter the API token" message from showTokenForm
    replace("status", `offline: ${err.message}`);
  }
}

// ---------- workspaces ----------

async function loadWorkspaces() {
  const select = document.getElementById("workspace-select");
  try {
    const list = await api("GET", "/workspaces");
    if (list.length === 0) {
      replace("workspace-summary", "No approved workspaces. Set SQUAFIX_WORKSPACE_ROOTS in .env.");
      return;
    }
    select.replaceChildren(...list.map((w) =>
      el("option", { value: w.id, text: w.available ? w.id : `${w.id} (missing)` })));
    state.workspace = list[0].id;
    await loadSummary();
  } catch (err) {
    replace("workspace-summary", errorBox(err));
  }
}

async function loadSummary() {
  if (!state.workspace) return;
  replace("workspace-summary", "loading…");
  try {
    const s = await api("GET", `/workspaces/${encodeURIComponent(state.workspace)}/summary`);
    const langs = s.languages.slice(0, 5).map((l) => `${l.language} (${l.files})`).join(", ");
    replace("workspace-summary", kv([
      ["files", s.total_files], ["folders", s.total_dirs], ["languages", langs || "—"],
      ["tooling", s.detected_tooling.join(", ") || "—"], ["hidden", s.hidden_count],
    ]));
  } catch (err) {
    replace("workspace-summary", errorBox(err));
  }
}

// ---------- approvals ----------

async function loadApprovals() {
  const status = document.getElementById("status-filter").value;
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  try {
    const items = await api("GET", `/approvals${query}`);
    const list = document.getElementById("approval-list");
    if (items.length === 0) {
      list.replaceChildren(el("li", { class: "muted", text: "Nothing here." }));
      return;
    }
    list.replaceChildren(...items.map((a) => el("li", {
      class: a.id === state.selectedId ? "selected" : "",
      onclick: () => showApproval(a.id),
    }, [
      badge(a.action.level, a.action.level), badge(a.status),
      el("strong", { text: a.action.kind + " " }),
      el("span", { text: `${a.action.workspace_id}:${a.action.target}` }),
      el("div", { class: "muted", text: `${a.action.summary} — by ${a.requested_by}` }),
    ])));
  } catch (err) {
    replace("approval-list", el("li", {}, errorBox(err)));
  }
}

async function showApproval(id) {
  state.selectedId = id;
  replace("detail", "loading…");
  try {
    const a = await api("GET", `/approvals/${id}`);
    const parts = [
      kv([
        ["id", a.id], ["status", a.status], ["kind", a.action.kind], ["level", a.action.level],
        ["workspace", a.action.workspace_id], ["target", a.action.target], ["summary", a.action.summary],
        ["requested by", a.requested_by], ["created", a.created_at], ["expires", a.expires_at],
        ["decision note", a.decision_note],
      ]),
    ];

    if (a.action.kind === "file.write") {
      parts.push(el("h3", { text: "Diff (file as it is now → proposed)" }));
      try {
        const d = await api("GET", `/approvals/${id}/diff`);
        parts.push(diffBlock(d.diff));
      } catch (err) { parts.push(errorBox(err)); }
    } else if (a.action.kind === "tests.run") {
      const p = a.action.payload;
      parts.push(el("h3", { text: "Command that will run" }));
      parts.push(el("pre", { text: [p.python, "-m", "pytest", "-q", "-p", "no:cacheprovider",
        "--color=no", "--junitxml=<tmp>", ...p.pytest_args].join(" ") + `\n(timeout ${p.timeout_seconds}s)` }));
    }

    parts.push(actionButtons(a));
    parts.push(el("div", { id: "action-result" }));
    replace("detail", ...parts);
    loadApprovals();
  } catch (err) {
    replace("detail", errorBox(err));
  }
}

function actionButtons(a) {
  const box = el("div", { class: "actions" });
  if (a.status === "pending") {
    box.append(
      el("button", { class: "ok", text: "Approve", onclick: () => decide(a.id, "approve") }),
      el("button", { class: "danger", text: "Reject", onclick: () => decide(a.id, "reject") }),
    );
  }
  if (a.status === "approved") {
    const label = a.action.kind === "tests.run" ? "Run tests now" : "Apply change now";
    box.append(el("button", { text: label, onclick: (e) => applyApproval(a.id, e.target) }));
  }
  if (box.childElementCount === 0) box.append(el("span", { class: "muted", text: `No actions (${a.status}).` }));
  return box;
}

async function decide(id, verb) {
  const note = window.prompt(`Optional note for ${verb}:`) ;
  if (note === null) return; // cancelled
  try {
    await api("POST", `/approvals/${id}/${verb}`, note ? { note } : undefined);
    await showApproval(id);
  } catch (err) {
    replace("action-result", errorBox(err));
  }
}

async function applyApproval(id, button) {
  if (!window.confirm("Perform this approved action now? This changes files or runs code.")) return;
  button.disabled = true;
  replace("action-result", el("div", { class: "muted", text: "running…" }));
  try {
    const result = await api("POST", `/approvals/${id}/apply`);
    const view = "status" in result ? testReport(result) : writeResult(result);
    await showApproval(id);
    replace("action-result", view);
  } catch (err) {
    button.disabled = false;
    replace("action-result", errorBox(err));
  }
}

function writeResult(r) {
  return el("div", {}, [
    el("h3", { text: "Change applied" }),
    kv([["path", r.path], ["created", r.created], ["bytes", r.bytes_written], ["backup", r.backup_path]]),
  ]);
}

function testReport(r) {
  const nodes = [
    el("h3", {}, [el("span", { text: "Test report " }), badge(r.status)]),
    kv([["total", r.total], ["passed", r.passed], ["failed", r.failed], ["errors", r.errors],
        ["skipped/xfail", r.skipped], ["exit code", r.exit_code], ["duration", `${r.duration_ms} ms`]]),
  ];
  if (r.failures.length) {
    const target = el("div");
    nodes.push(el("div", { class: "actions" }, [
      el("button", { class: "secondary", text: "Analyze failures with AI (1 LLM call)",
        onclick: (e) => analyzeFailures(r.approval_id, e.target, target) }),
    ]), target);
    nodes.push(el("h3", { text: "Failures" }));
    for (const f of r.failures) {
      nodes.push(el("div", {}, [badge(f.kind, "failed"), el("strong", { text: f.name })]));
      nodes.push(el("pre", { text: f.message }));
    }
  }
  nodes.push(el("h3", { text: "Output (tail)" }), el("pre", { text: r.stdout_tail || "(empty)" }));
  if (r.stderr_tail) nodes.push(el("pre", { text: r.stderr_tail }));
  return el("div", {}, nodes);
}

async function analyzeFailures(approvalId, button, target) {
  button.disabled = true;
  target.replaceChildren(el("div", { class: "muted", text: "analysing… (can take up to a minute)" }));
  try {
    const a = await api("POST", `/tests/reports/${approvalId}/analyze`);
    target.replaceChildren(
      el("h3", { text: `AI analysis (${a.provider}) — suggestions only, nothing was changed` }),
      el("pre", { text: a.analysis }),
      el("div", { class: "muted", text: `files used: ${a.files_used.join(", ") || "none"}` }),
    );
  } catch (err) {
    button.disabled = false;
    target.replaceChildren(errorBox(err));
  }
}

// ---------- chat (orchestrator) ----------

const ACTION_LABELS = {
  ask: "Answer", dev_review: "Dev Agent · code review", devops_review: "DevOps Agent · Docker/CI review",
  qa_test_plan: "QA Agent · test plan", test_run: "Test run proposal", clarify: "Need more detail",
};

function chatMessage(cls, children) {
  const log = document.getElementById("chat-log");
  if (log.firstElementChild && log.firstElementChild.classList.contains("muted")) log.replaceChildren();
  const node = el("div", { class: `msg ${cls}` }, children);
  log.append(node);
  log.scrollTop = log.scrollHeight;
  return node;
}

function reviewButton(approvalId, label) {
  return el("div", { class: "actions" }, [
    el("button", { text: label, onclick: async () => {
      document.getElementById("status-filter").value = "pending";
      await loadApprovals();
      await showApproval(approvalId);
      document.getElementById("detail").scrollIntoView({ behavior: "smooth" });
    } }),
  ]);
}

function findingList(findings) {
  if (!findings.length) return el("div", { class: "muted", text: "No findings." });
  return el("div", {}, findings.map((f) => el("div", { class: "finding" }, [
    badge(f.severity, f.severity),
    el("strong", { text: f.title }),
    el("div", { class: "muted", text: `${f.file}${f.line ? ":" + f.line : ""} · ${f.category} · ${f.source}` }),
    f.suggestion ? el("div", { text: `→ ${f.suggestion}` }) : null,
  ])));
}

function agentResult(action, r) {
  if (action === "ask") {
    return [el("div", { class: "answer", text: r.answer }),
            el("div", { class: "muted", text: `files used: ${r.files_used.join(", ") || "none"}` })];
  }
  if (action === "dev_review" || action === "devops_review") {
    return [el("div", { class: "answer", text: r.summary }), findingList(r.findings),
            el("div", { class: "muted", text: `files reviewed: ${r.files_reviewed.join(", ")}` })];
  }
  if (action === "qa_test_plan") {
    const nodes = [el("div", {}, r.scenarios.map((s) => el("div", { class: "finding" }, [
      badge(s.priority, s.priority === "high" ? "major" : s.priority === "medium" ? "minor" : ""),
      el("strong", { text: `${s.id} ${s.title}` }),
      el("div", { class: "muted", text: `${s.type}${s.expected ? " · expected: " + s.expected : ""}` }),
    ])))];
    if (r.notes) nodes.push(el("div", { class: "answer", text: r.notes }));
    if (r.approval) {
      nodes.push(el("div", { text: `Test file ${r.test_path} proposed — not written yet.` }));
      nodes.push(reviewButton(r.approval.id, "Review the test file (diff) →"));
    } else if (r.not_proposed_reason) {
      nodes.push(el("div", { class: "error-box", text: `Not proposed: ${r.not_proposed_reason}` }));
    }
    return nodes;
  }
  if (action === "test_run") {
    return [el("div", { text: "Test run proposed — nothing has run yet." }),
            el("pre", { text: r.command.join(" ") }),
            reviewButton(r.approval.id, "Review the test run →")];
  }
  return [el("pre", { text: JSON.stringify(r, null, 2) })];
}

function orchestrationView(r) {
  const nodes = [el("div", {}, [
    badge(ACTION_LABELS[r.action] || r.action, r.action === "clarify" ? "clarify" : "action"),
    el("span", { class: "muted", text: r.reason }),
  ])];
  if (r.action === "clarify") {
    nodes.push(el("div", { class: "answer", text: r.message }));
  } else if (r.dispatched && r.result) {
    nodes.push(...agentResult(r.action, r.result));
  } else {
    nodes.push(el("div", { text: "Plan only (the agent was not run). Tick \"Run the chosen agent\" to run it." }));
    nodes.push(el("pre", { text: `${r.endpoint}\n${JSON.stringify(r.params, null, 2)}` }));
  }
  if (r.dropped_paths.length) {
    nodes.push(el("div", { class: "muted", text: `ignored (not in workspace): ${r.dropped_paths.join(", ")}` }));
  }
  return nodes;
}

// What each agent choice costs, shown under the chat box.
const MODE_COST = {
  agent: () => "Agent: works in steps (reads, searches, then proposes) · 1 LLM call per step, up to 6 · slowest",
  auto: (dispatch) => dispatch ? "Auto: 2 LLM calls (pick the agent, then run it) · slowest"
                               : "Auto, plan only: 1 LLM call · nothing is run",
  ask: () => "Ask: 1 LLM call · name files in your message to include them",
  dev_review: () => "Review code: 1 LLM call · name the file(s), e.g. app/main.py",
  qa_test_plan: () => "Write tests: 1 LLM call · name the source file; the test file is only proposed",
  devops_review: () => "Docker/CI: 1 LLM call + free static checks · no file named = finds them",
  devops_static: () => "Docker/CI (free): static checks only · 0 LLM calls · instant",
  test_run: () => "Run tests: 0 LLM calls · only proposes the run; you approve it below",
};

function chatMode() {
  return document.querySelector('input[name="mode"]:checked').value;
}

function updateChatCost() {
  const mode = chatMode();
  const dispatch = document.getElementById("chat-dispatch");
  dispatch.disabled = mode !== "auto";  // a picked agent always runs; agent mode has its own loop
  dispatch.parentElement.classList.toggle("disabled", dispatch.disabled);
  replace("chat-cost", `${MODE_COST[mode](dispatch.checked)} · Enter = send, Shift+Enter = new line`);
}

const RUN_STATUS = { finished: "finished", max_steps: "step limit reached", stopped: "stopped" };

function agentRunView(r) {
  const nodes = [
    el("div", {}, [
      badge(`Agent · ${RUN_STATUS[r.status] || r.status}`, r.status === "finished" ? "action" : "clarify"),
      el("span", { class: "muted", text: `${r.steps.length} steps · ${r.llm_calls} LLM calls` }),
    ]),
    el("div", { class: "answer", text: r.summary }),
  ];
  for (const p of r.proposals) {
    nodes.push(el("div", { class: "finding" }, [
      badge(p.kind === "tests.run" ? "execute" : "write", p.kind === "tests.run" ? "execute" : "write"),
      el("strong", { text: `${p.target} ` }),
      el("span", { class: "muted", text: p.summary }),
      reviewButton(p.approval_id, "Review →"),
    ]));
  }
  const details = el("details", {}, [el("summary", { text: "Show the steps" })]);
  for (const s of r.steps) {
    const args = Object.keys(s.args).length ? " " + JSON.stringify(s.args) : "";
    details.append(el("div", { class: "finding" }, [
      badge(`${s.index}. ${s.tool}`, s.ok ? "" : "failed"),
      el("span", { text: s.thought }),
      args ? el("div", { class: "muted", text: args.trim() }) : null,
      s.observation ? el("pre", { text: s.observation }) : null,
    ]));
  }
  nodes.push(details);
  return nodes;
}

async function sendChat(event) {
  event.preventDefault();
  if (!state.workspace) return;
  const input = document.getElementById("chat-input");
  const request = input.value.trim();
  if (request.length < 3) return;
  const mode = chatMode();
  const dispatch = mode !== "auto" || document.getElementById("chat-dispatch").checked;
  const button = document.getElementById("chat-send");
  const body = { request, dispatch };
  if (mode !== "auto" && mode !== "agent") body.action = mode;

  chatMessage("user", [el("span", { text: request })]);
  const waiting = mode === "agent" ? "working in steps… (can take 30–90 seconds)"
    : mode === "auto" && dispatch ? "thinking… (picking the agent, then running it)"
    : mode === "devops_static" || mode === "test_run" ? "working…" : "thinking…";
  const reply = chatMessage("bot", [el("span", { class: "muted", text: waiting })]);
  input.value = "";
  button.disabled = true;
  const started = performance.now();
  try {
    const ws = encodeURIComponent(state.workspace);
    const r = mode === "agent"
      ? await api("POST", `/workspaces/${ws}/agents/run`, { goal: request, max_steps: 6 })
      : await api("POST", `/workspaces/${ws}/agents/orchestrate`, body);
    reply.replaceChildren(...(mode === "agent" ? agentRunView(r) : orchestrationView(r)));
    const seconds = ((performance.now() - started) / 1000).toFixed(1);
    reply.append(el("div", { class: "muted", text: `took ${seconds}s` }));
    if ((r.dispatched && r.result && r.result.approval) || (r.proposals && r.proposals.length)) loadApprovals();
    loadStatus();  // LLM call counter
  } catch (err) {
    reply.replaceChildren(errorBox(err));
  } finally {
    button.disabled = false;
    input.focus();
    document.getElementById("chat-log").scrollTop = document.getElementById("chat-log").scrollHeight;
  }
}

// ---------- test run proposal ----------

async function proposeTestRun(event) {
  event.preventDefault();
  if (!state.workspace) return;
  const paths = document.getElementById("tr-paths").value.split(",").map((p) => p.trim()).filter(Boolean);
  const keyword = document.getElementById("tr-keyword").value.trim();
  const body = { paths };
  if (keyword) body.keyword = keyword;
  try {
    const p = await api("POST", `/workspaces/${encodeURIComponent(state.workspace)}/tests/runs`, body);
    replace("test-run-result", el("div", { text: "Proposed — review and approve it on the right." }));
    document.getElementById("status-filter").value = "pending";
    await loadApprovals();
    await showApproval(p.approval.id);
  } catch (err) {
    replace("test-run-result", errorBox(err));
  }
}

// ---------- wiring ----------

document.getElementById("workspace-select").addEventListener("change", (e) => {
  state.workspace = e.target.value;
  loadSummary();
});
document.getElementById("status-filter").addEventListener("change", loadApprovals);
document.getElementById("refresh").addEventListener("click", () => { loadStatus(); loadApprovals(); });
document.getElementById("test-run-form").addEventListener("submit", proposeTestRun);
document.getElementById("chat-form").addEventListener("submit", sendChat);
document.getElementById("chat-modes").addEventListener("change", updateChatCost);
document.getElementById("chat-dispatch").addEventListener("change", updateChatCost);
updateChatCost();
document.getElementById("chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    document.getElementById("chat-form").requestSubmit();
  }
});
document.getElementById("token-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = document.getElementById("token-input");
  sessionStorage.setItem(TOKEN_KEY, input.value.trim());
  input.value = "";
  document.getElementById("token-form").hidden = true;
  loadAll();
});

function loadAll() {
  loadStatus();
  loadWorkspaces();
  loadApprovals();
}

async function start() {
  try {
    const health = await api("GET", "/health");  // public: tells us whether a token is needed
    if (health.auth_required && !sessionStorage.getItem(TOKEN_KEY)) {
      showTokenForm("Enter the API token to continue.");
      return;
    }
  } catch { /* loadStatus reports the error */ }
  loadAll();
}

start();

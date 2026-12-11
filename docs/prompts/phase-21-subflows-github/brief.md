# Phase 21 — Subflows and GitHub poll sources (brief)

Status: written 2026-12-11 after Phase 20 closed on `integ/phase-13`
(tip `37bdbd19`, "Merge chore/p20-closeout"; `docs/research/2026-12-friday-v2-plan.md`
§G). The owner chose the scope: **subflows + GitHub polls**. Both were
explicitly deferred by Phase 20 (brief "Deferred": "Subflows (ADR-019
decision 6): not small", "a GitHub issue-list read (… a new pinned MCP
tool)"; ADR-024 decision 7) and both need no owner hardware or money; the
GitHub half needs one owner step on an account the owner already has (a
PAT permission, below). Each item was re-checked against the code below;
nothing listed here exists yet. Integration branch: `integ/phase-13`. Not
started; every branch below is reviewed by an independent Sonnet reviewer
(APPROVE) before it merges. Everything stays on this Mac: no new sidecar, no
new published port, no new listener, no new Python dependency, no new
secret. ADR-025 (Proposed) is written with this brief and lands with this
docs change (`docs/p21-brief`); each implementing branch adds an "As
landed" note to the decision it implements.

**Implementation policy (as Phases 19 and 20).** Implementing agents make
**no real network call** — no real GitHub, no owner PAT, no sidecar. The
GitHub tools are exercised against the existing in-process fake
`github-mcp-server` (`connectors/tests/fakes.py:229`–`:343`,
`build_github_server` / `install_github`: the SDK's own server over an ASGI
transport behind the `mcp_client._connect_http` seam, i.e. an httpx-level
mock of the real client path) and, where a raw HTTP shape is needed,
`httpx.MockTransport`. The autouse non-loopback `connect` guard in
`backend/conftest.py` stays on. Preflight checks configuration and stored
state only; the one live GitHub call is an owner probe behind
`FRIDAY_OWNER_PROBE=1` + TTY + `yes` (D10), never run by an agent or CI.

## Goal
Two n8n-style capabilities, inside Friday's rules:
1. **Subflows.** A flow step runs another flow of the same workspace and
   gets its output, so the owner builds one "summarise these items" or
   "propose a Slack message about X" flow and reuses it from several
   triggers instead of copying steps. The callee keeps its **own** approved
   version, its **own** allowlist and its **own** cards: nothing a caller
   approves ever approves a callee's write.
2. **GitHub poll sources.** A poll-triggered flow (Phase 20 D5) can watch
   **new issues** and **new pull requests** of a repository the owner has
   registered, through the existing GitHub connector (the official
   `github-mcp-server` in its sidecar; the PAT never leaves it).
3. Small carry-over: the flow list's `error_flow_warning` costs two queries
   per row that has an error flow; fold it into one query for the list.

**Nothing widens a rule:** a subflow child starts only from an approved,
enabled callee whose exact version the caller's approval pinned; it runs in
its own unattended context with its own allowlist; chains share the existing
depth cap of 3 (ADR-024 decision 2); no write is retried; every card is
decided by the owner on the web (ADR-004). A GitHub poll reads only a
registered repository with literal arguments, stores digests only, and its
attacker-controlled titles stay fenced data.

## Non-goals
- **No inline (same-task) child execution, no parallel children, no
  subflow inside `foreach`, no dynamic callee** (the callee is a literal
  flow id in the definition; a template there is refused).
- **No approval inheritance in either direction:** a caller's approval does
  not approve the callee version (it only pins it), and a caller's card
  never decides a callee's card. The callee's `approval` steps make their
  own cards.
- No subflow drafting by the assistant (`flows/drafting.py` vocabulary is
  unchanged; a drafted definition is validated like any other, so a
  model-written `subflow` step is still checked, but the prompt does not
  offer the kind).
- No GitHub write (no issue comment, label or close), no GitHub
  notifications (`list_notifications` needs a classic PAT with the
  `notifications` scope, i.e. a token wider than the registered repos —
  rejected), no "issue updated" triggers (new items only, D7), no issue or
  PR **bodies** (titles and metadata only), no GitHub webhooks (a public
  listener, ADR-020 decision 6), no ETag/conditional requests (not reachable
  through the MCP server, D7), no GitHub App auth, no new secret storage.
- No change to `github_pr_status`, `github_ci_status`, `github_branch_head`
  or `github_open_pr` (their schemas, pins, serializers and the harness's use
  in `harness/pull_requests.py` stay byte-identical).

## Baseline (verified against the code)

### Flows (Phases 14 and 20; ADR-019, ADR-024)
- **Schema.** `flows/schema.py:19` `TRIGGER_KINDS = {manual, schedule,
  webhook, event, error, poll}`; `:20` `STEP_KINDS = {read, transform,
  foreach, notify, llm, approval}`; `:38`–`:45` `_STEP_KEYS` (strict;
  `retry` accepted as a key everywhere so that a misplaced one is
  `retry_not_allowed`, `:105`, `:124`–`:126`). `kind_approval` (`:200`)
  refuses an approval step inside a loop (`approval_in_loop`): **a run
  resumes by top-level index only**. Trigger validation dispatches at
  `:239`–`:253` (poll → `flows.polling.poll_trigger_problems`, everything
  else → `flows.schedule.trigger_problems`, `schedule.py:35`, where
  `manual`/`webhook`/`error` take no other key). `read_tools_used` (`:299`)
  walks `read` steps and the poll trigger.
- **Models.** `flows/models.py:144`–`:157` `FlowRun.TriggerKind` (`manual`,
  `schedule`, `webhook`, `event`, `error`, `poll`); `trigger_kind`
  `max_length=10` (`:161`); `ATTENDED_TRIGGERS = {MANUAL}` (`:157`);
  `FlowRun.state` holds a paused run's resume material and
  `waiting_request_id` the card it waits on (`:174`–`:178`);
  `trigger_depth` 0–3 (4 for an error run, `:179`–`:183`). `Flow.trigger_kind`
  (`:42`) is denormalised and written only by `triggers.sync_trigger`
  (`triggers.py:196`). **No run knows a parent run.**
- **Engine.** `flows/engine.py:552` `step_approval` creates the card,
  writes the run `waiting` with `state = {steps, next, approval_step,
  executed, position, stored_bytes, retry_slept, messages}` (`:588`–`:604`)
  and raises `Paused` (`:621`); `_execute_run` (`:770`) resumes by claiming
  `status=waiting, waiting_request_id=…, state has "approval_step"`
  (`:776`–`:781`) and continues at `state["next"]` (`:812`). The wall-time
  deadline is per segment (`Engine.__init__`, `:249`: `_monotonic() +
  FLOWS_RUN_TIMEOUT_S`); `executed` and `stored_bytes` are carried across a
  pause in `state` (`:800`–`:804`). Unattended runs re-verify their version
  (`verified_allowlist`, `:657`: approved, flow enabled, sha256,
  recomputed allowlist equals stored, no drift) and open
  `unattended_run(f"flowrun:{run.pk}", allowed_effects=…)` inside the task
  (`:698`–`:709`). The terminal write calls `triggers.run_terminal`
  (`:851`, also `:728`).
- **Services.** `start_unattended_run` (`services.py:455`) starts with
  `deny_if_unattended("flow_run_start")` (`:463`): **no run, and no
  unattended context, can start a run** ("cron cannot create cron",
  ADR-019 decision 6). It enforces `FLOWS_RUNS_PER_DAY` under a workspace
  row lock and `_lock_live_enabled` (`:401`). `cancel_run` (`:535`) cancels
  and revokes a waiting run's card; `trash_flow` (`:675`) cancels every live
  run of the flow.
- **Triggers.** `triggers.run_terminal` (`triggers.py:509`) emits
  `flows.run_finished` and calls `enqueue_for_terminal` (`:409`), which
  enqueues `flows.run_finished` watchers (source flow excluded) and, for a
  `failed` run whose trigger is in `ERROR_SOURCE_TRIGGERS = {schedule,
  webhook, event, poll}` (`:69`), the flow's error flow (`_enqueue_error`,
  `:481`; input `failed_input`, `:449`).
- **Resume plumbing.** A card decision dispatches `flows.tasks.resume_run`
  (`signals.py`, `post_save` on `ApprovalRequest`; `tasks.py:29`, keyed by
  the request id); a lost dispatch is caught by `services._resume_decided`
  (`:343`) from the tick (`reap_stuck_runs`, `:384`).
- **Allowlist.** `flows/approval.py:79` `effect_allowlist(definition)`
  (`read_tool` entries with `spec_fingerprint`, `approval_request`,
  `gateway`, `flow_notify`); `:170` `allowlist_effects` derives the
  `(effect, subject)` pairs of the context; `:184` `drifted` checks
  `read_tool` entries only. `TRUSTED_ROOTS = {"now"}` (`:23`): every other
  template root — `input`, `steps.*`, loop variables — is **derived** and can
  never fill a scope or destination field (`pinning_problems`, `:131`).
  **Surprise:** ADR-019 decision 6 says "a `subflow` pins its child by
  version sha256 and the child's allowlist is folded into the parent's at
  approval"; nothing implements either half, and folding the child's
  *effects* into the parent's *context* would let the parent's own steps
  use the child's tools. This brief keeps the pin and folds the child's
  allowlist into the parent's **review and drift check only** (D4).
- **Flow list N+1 (carry-over C).** `FlowListView.get` (`views.py:101`–`:112`)
  `select_related("poll_state").prefetch_related("versions")` but not the
  error flow; `FlowSerializer.get_error_flow_warning` (`serializers.py:114`)
  calls `services.error_flow_warning` (`services.py:188`), which runs
  `Flow.objects.filter(pk=flow.error_flow_id).first()` (`:193`) and then
  `triggers.approved_trigger(target)` (`triggers.py:151`, one more query):
  **two queries per row with an error flow**, in both the list and the
  trash list (`views.py:234`–`:246`).
- **Imports.** `pyproject.toml:938`: `flows` may import only core,
  workspaces, accounts, audit, tools, ai_core, approvals (models, services)
  and the memory scrubber; nothing new is needed.

### Poll triggers (Phase 20 D5)
- `tools.registry.PollItems(list_path, key, max_items, limit_arg)`
  (`registry.py:352`); the connector manifest check requires `max_items` to
  equal the serializer's `limit_arg` maximum; `FLOWS_POLL_SEEN_MAX` (1 000)
  ≥ 10 × `max_items` (system check `flows.E001`).
- `flows/polling.py:256` `_read` maps a non-transient `ReadToolError` —
  **including `rate_limited`** — to `read_refused` (`:284`–`:287`);
  `:299` `extract_items` reports `poll_truncated` when the result has **no
  reduced structure** for any reason (`:305`–`:306`). Failure outcomes
  (`:79`–`:92`) count toward `failures` and, from
  `FLOWS_POLL_FAILURE_BACKOFF` (10), double the interval (`poll_interval`,
  `:162`). There is no notion of "the provider asked us to wait".

### GitHub connector (Phase 5 branch 5, ADR-010)
- **MCP, not native.** `connectors/manifests/github.py`: the official
  `github-mcp-server` v1.12.2, digest-pinned (`:47`–`:50`), in **stdio mode
  behind Friday's stdio↔HTTP bridge in its own sidecar** so that Friday
  never holds the PAT (`:3`–`:12`). The PAT is `GITHUB_PERSONAL_ACCESS_TOKEN`
  in the `github-mcp` sidecar's environment only
  (`deploy/docker/compose.yml:352`–`:356`); Friday-side config is the URL
  `GITHUB_MCP_URL` only. **There is no token in Postgres, the vault or any
  Friday process**, and none is needed for this phase.
- **Tool ceiling, three layers.** `--tools=pull_request_read,actions_list,
  get_commit,create_pull_request` and `BRIDGE_ALLOWED_TOOLS` (same list) in
  compose (`:352`–`:353`, pinned equal to `SERVER_TOOLS` by
  `connectors/tests/test_github.py:389`–`:404`), the manifest's four
  `ToolPolicy`s (`:299`–`:339`), and the PAT's permissions (`contents:
  read`, `pull_requests: write`, `actions: read`, `metadata: read`,
  registered repos only — `docs/mcp/github.md` "Credentials").
- **Reads.** `github_pr_status`, `github_ci_status`, `github_branch_head`,
  all `flow_read=True` (`_read`, `:272`–`:285`), none with `poll_items`.
  **There is no issue or pull-request list read.** The twin lists
  `list_pull_requests` as "named in the Step-0 spike, not listed in v1"
  (`docs/mcp/github.md`, "Tools the server offers that are deliberately NOT
  listed").
- **Repo allowlist.** Every GitHub tool's `scope_check`
  (`connectors/github.py:84`) canonicalises `owner/repo` and requires a
  `HarnessRepo` of the **calling workspace** (resolver registered by
  `harness/apps.py:18`, `harness/pull_requests.py:70`), before any network
  traffic; `classify` (`:92`) makes a `sensitive` repo's call `personal`.
  So "the repos the owner configured" already exists: the workspace's
  registered `HarnessRepo`s. No new owner setting.
- **JSON-in-text.** The server answers with JSON in a text block and no
  `structuredContent`. `perform_read` (`connectors/reads.py:176`) returns
  `structured` over the flow channel only when the server gave one
  (`:282`), so a GitHub read is **never pollable today** — this is why
  Phase 20 left `github_ci_status` out (ADR-024 decision 5, "As landed").
  `parse_json_result` (`:121`) parses such text only for Friday-internal
  `as_data` callers. An `isError` result becomes `ReadToolError("tool_error")`
  (`:244`) whatever it says; **GitHub's HTTP status, `Retry-After` and
  `X-RateLimit-*` headers never reach Friday** (the server, not Friday,
  speaks HTTP to `api.github.com`).
- **Fakes.** `connectors/tests/fakes.py:229`–`:343` serves exactly the
  pinned schemas from `SERVER_SCHEMAS` and records every call.

### Preflight
`ops/preflight.py:5023`–`:5042` `check_flows` (`flows_ai`, `flows_beat`,
`flows_credential_key`, `flows_schedules`, `flows_allowlists`,
`flows_triggers`, `flows_polls`, `flows_error_flows`, `flows_recent_runs`);
`:5175` `check_connectors`. Owner probes are gated by
`FRIDAY_OWNER_PROBE=1` + TTY + `yes` (`:6192`, `:6355`).

## Decisions

### D1 — Where each piece lives (one-way imports)
| Piece | Lives in | Reached by |
|---|---|---|
| `subflow` step and trigger kind, schema | `flows.schema`, `flows.schedule.trigger_problems` | — |
| Call graph, start, resume, pin (new module) | `flows.subflows` | `flows.engine`, `flows.services`, `flows.triggers.run_terminal`, `flows.tasks` |
| Subflow allowlist entry and drift | `flows.approval` | `engine.verified_allowlist`, `services.preview_version`, preflight |
| Child/parent link | `FlowRun.parent_run`, `FlowRun.subflow` | views (through `for_actor()`) |
| MCP result reducer + error classifier hooks | `connectors.manifest.ToolPolicy` (`reduce`, `classify_error`), applied in `connectors.reads.perform_read` | every read of a tool that declares them |
| GitHub list tools, reducers | `connectors.manifests.github`, `connectors.github` | the registry (existing `register_reads`) |
| Rate-limited poll outcome and backoff | `flows.polling` | the tick (`run_due_polls`) |

No new app and no new import edge: `flows` still imports neither
`connectors` nor `harness`; the GitHub tools reach flows through
`tools.registry` only. Each branch's reviewer runs `uv run ruff check . &&
uv run lint-imports`.

### D2 — The subflow definition (callee trigger, caller step)
- **Callee: a new trigger kind `{"kind": "subflow", "inputs": [...],
  "output": "<step id>" | ""}`.** A flow is callable only when its
  **approved** version has this trigger (the `error` trigger pattern of
  Phase 20 D4): such a flow never runs on a schedule, an event, a poll or a
  webhook, only as a child (and manually, attended, while the owner tests a
  draft). `inputs` is a list of 0–10 distinct names (`STEP_ID_RE`, not a
  reserved root); `output` names a **top-level** step of the callee that is
  not an `approval` step (`subflow_output_invalid`), or `""` (the child
  returns `null`). Unknown keys → `unknown_keys`. `trigger_kind` "subflow"
  fits `max_length=10`; `FlowRun.TriggerKind.SUBFLOW` is added;
  `sync_trigger` sets `trigger_kind="subflow"` and `next_run_at=None` (no
  claim, drain or poll ever selects it). `start_unattended_run` refuses
  `trigger_kind="subflow"` (only `flows.subflows.start_child` creates such
  runs).
- **Caller: a new step kind `subflow`.** Keys `{"id", "kind", "when",
  "flow", "input"}`:
  - `flow` — a **literal** flow UUID string (any `{{`/`}}` →
    `templates_not_allowed`; not a UUID → `subflow_invalid`);
  - `input` — an object whose keys are names and whose values are a literal
    or a template (`templates.check` with the caller's roots), rendered
    against the caller's context at run time;
  - `when` — as on every step.
  **Top level only** (`subflow_in_loop`, the `approval_in_loop` rule: a run
  resumes by top-level index). `retry` → `retry_not_allowed` (automatic:
  `subflow ∉ RETRY_STEP_KINDS`). At most `FLOWS_SUBFLOW_STEPS_MAX` (5)
  subflow steps per definition (`too_many_subflows`). The step is part of
  the definition, hence of its sha256.
- **Workspace checks** (in `flows.subflows.subflow_problems(definition, *,
  flow, actor)`, called by `create_version` and by `preview_version(actor=…)`
  at approval, the `event_trigger_problems` pattern): the target is
  reached with `Flow.objects.for_actor(actor, workspace=flow.workspace)
  .filter(pk=…, workspace_id=flow.workspace_id)` — another workspace, a
  trashed or unknown id → `subflow_invalid`; the flow itself →
  `subflow_cycle`. At **approval** (and on the version review) the target
  must also be enabled and have an approved `subflow`-trigger version
  (`subflow_not_callable`), and every `input` key must be one of its
  declared `inputs` (`subflow_input_mismatch`). These two are
  **review-only**: `create_version` refuses on every other problem (as it
  does for `event_trigger_problems` today, `services.py:212`–`:214`), but
  not on these, so the owner can save a caller before its callee is
  approved and build bottom-up; they block approval. The graph checks are
  D3.

### D3 — Call graph, depth and cycles (static and at run time)
- **One depth for everything.** A child run's `trigger_depth` is its
  parent's + 1, and `FLOWS_EVENT_MAX_DEPTH` (3, ADR-024 decision 2) bounds
  both kinds of link together: a manual or scheduled root (depth 0) can nest
  three levels; an event run at depth 2 can call one level; an error run
  (depth up to 4) at depth ≥ 3 cannot call at all. Events emitted while a
  child executes carry the child's depth (`engine._execute` already sets
  `current_run_depth` for every run), so a child cannot be used to restart
  the event chain at 0.
- **Static graph (save and approval).** `subflows.call_graph(workspace_id)`
  builds the edges `caller → callee` from every **approved** version of the
  workspace's live flows (one query: `FlowVersion.objects.filter(
  status=approved, flow__workspace_id=…, flow__deleted_at=None)
  .values("flow_id", "definition")`), replaces the candidate flow's own
  edges by the candidate definition's, and refuses (a) any cycle through the
  candidate (`subflow_cycle`; self-call included) and (b) a longest chain
  through the candidate — longest path *into* it plus longest path *out of*
  it — over `FLOWS_EVENT_MAX_DEPTH` levels (`subflow_too_deep`). Run at
  `create_version`, at approval of a caller **and** at approval of a callee
  (approving a callee that now calls one of its own callers is refused).
- **Run time (defence in depth).** Before creating a child,
  `start_child` walks the `parent_run` chain (≤ 3 indexed lookups) and
  refuses with the step code `subflow_cycle` if the callee's flow id is the
  current flow or any ancestor's, and `subflow_too_deep` if the child's
  depth would exceed the cap. Because every caller pins its callee's exact
  version (D4), a cycle can only appear at run time through a version that
  the static check would have refused; the run-time check is the backstop.

### D4 — Approval, pinning and drift (ADR-019 decision 6 made concrete)
- **Pin, do not fold into the context.** `approval.effect_allowlist(
  definition, *, workspace_id)` gains one entry per distinct callee:
  `{"effect": "subflow", "subject": "<callee flow id>", "fingerprint":
  "<callee approved version sha256>:<allowlist_hash(callee stored
  allowlist)>"}` (empty fingerprint when the callee has no approved
  `subflow` version — never approvable, D2). The workspace argument scopes
  the callee lookup (`flow__workspace_id=…, flow__deleted_at=None,
  status=approved`); every caller (`preview_version`, `verified_allowlist`,
  preflight) passes `version.flow.workspace_id`. `allowlist_effects`
  derives `("subflow", "<callee id>")` from it (no change to the function:
  it already maps every entry to its pair) — the **only** effect the
  parent's context gains. The callee's own reads, purposes and cards are
  **not** added to the parent's context: the child runs in its own task,
  in its own `flowrun:<child>` context, from its own verified allowlist.
- **Review shows the folded picture.** `preview_version` adds
  `subflows: [{flow_id, name, version: number, allowlist: <callee stored
  allowlist>, nested: [...]}]` (recursively, at most 3 levels), so the owner
  sees every effect the tree can have before approving; the approval screen
  renders it (branch 2). The allowlist hash the owner echoes covers the
  `subflow` entries (and therefore the callee pins), so a callee re-approved
  between review and approve is a `conflict`.
- **Drift.** `approval.drifted(stored)` also recomputes each `subflow`
  entry's fingerprint; a mismatch (callee re-approved, retired, trashed,
  purged, or its own allowlist changed) is drift, so the caller's next
  start fails `allowlist_drift` (existing code path, `verified_allowlist`)
  until the owner re-approves the caller. **Re-approval is bottom-up**: a
  re-approved callee drifts every approved caller (preflight
  `flows_subflows` lists them, the flow page shows `subflow_warning`). A
  disabled-but-approved callee is **not** drift (the pin holds); the step
  fails `subflow_unavailable` at run time.
- **No approval inheritance.** Approving a caller approves nothing in the
  callee: the callee version must already be approved by the owner, and its
  `approval` steps create their own cards in the child run, decided like any
  other card. A structural test pins that `start_child` never calls
  `approve_version`, `approve_request` or `create_request`.
- **"A run cannot start a run" gets exactly one exception.** `start_child`
  calls `deny_if_unattended("subflow", subject=str(callee_id))`: allowed
  inside an unattended parent **only** when the parent's verified allowlist
  holds that pair (i.e. the callee is named literally in the approved
  definition and pinned); `start_unattended_run`'s
  `deny_if_unattended("flow_run_start")` is unchanged. An attended manual
  run of a draft has no context; its child still runs only from the
  callee's approved version, unattended (D5), and the pin check is skipped
  (a draft pins nothing) — the callee must still be callable.

### D5 — Execution: a child is its own run, the parent waits like on a card
- **Why a child run, not inline.** Inline execution would need nested resume
  positions the moment a callee has an `approval` step (the reason ADR-024
  decision 7 deferred subflows). A child `FlowRun` has its own top-level
  resume position, its own step rows, audit request id (`flowrun:<child>`)
  and context; the parent waits on it exactly as it waits on a card. No
  existing resume path changes shape.
- **Models.** `FlowRun.parent_run` (nullable self-FK, `on_delete=SET_NULL`,
  indexed, `related_name="subflow_runs"`) and `FlowRun.subflow` (JSON,
  default `{}`): for a child `{"parent_step": <step id>, "budget_in":
  {executed, stored_bytes, retry_slept, deadline_at}, "budget_out": {…},
  "result": <bounded output> | null, "result_truncated": bool}`. Parent and
  child always share the workspace (enforced in `start_child`).
- **Call (`engine.step_subflow`, top level).** Render `input` (scrubbed,
  ≤ `FLOWS_SUBFLOW_INPUT_MAX_BYTES` 8 192, else `limit_exceeded`), then
  `subflows.start_child(parent_run, step, child_input, budget)` which, in
  **one transaction**: `deny_if_unattended("subflow", subject=…)`; re-reads
  the callee (same workspace, live, enabled → else `subflow_unavailable`;
  approved `subflow` version → else `subflow_unavailable`; for an
  unattended parent its sha256 + allowlist hash equal the pin in the
  parent's stored allowlist → else `subflow_drift`); the run-time graph
  checks (D3); the workspace row lock and `FLOWS_RUNS_PER_DAY` (a child is a
  run; over it → `subflow_throttled`); creates the child (`trigger_kind=
  subflow`, `requested_by` = the workspace owner, `trigger_depth` = parent +
  1, `parent_run`, `subflow.parent_step`, `budget_in`); moves the parent
  `running → waiting` with `state = {steps, next, subflow_step, child_run,
  executed, position, stored_bytes, retry_slept, messages}` (no
  `approval_step` key, `waiting_request_id` stays null); audits
  `flow.subflow_started` and the child's `flow.run_requested`
  (`trigger=subflow`, `depth`, `parent_run`); dispatches the child's
  `execute_run` on commit. The step row is recorded `succeeded` with
  output `{"run_id": <child>, "status": "running"}` and the engine raises
  `WaitingOnChild` (handled like `Paused`; a parent cancelled meanwhile →
  the child is cancelled and the parent ends `cancelled`, the
  `step_approval` withdraw pattern, `engine.py:605`–`:620`).
- **Child.** `execute_run(child)` → unattended (`subflow ∉
  ATTENDED_TRIGGERS`) → `verified_allowlist(child.version_id)` → its own
  `unattended_run(f"flowrun:{child}")` → `_execute`. Its input is the
  rendered `input` object (an `input` root: derived, so the callee's own
  pinning rules hold unchanged). Its `approval` steps make their own cards
  (origin `flow`, counted against `FLOWS_MAX_PENDING_CARDS`); since a parent
  waits on at most one child and a child on at most one card, **a call tree
  has at most one pending card at a time**.
- **Shared budgets.** The child's engine starts with the parent's counters
  (`budget_in`): `executed` (so `FLOWS_MAX_EXECUTED_STEPS` bounds the
  **whole tree**, not each run), `stored_bytes` (`FLOWS_RUN_OUTPUT_MAX_BYTES`
  likewise) and `retry_slept` (`FLOWS_RETRY_MAX_TOTAL_S` likewise). Wall
  time: the child's first segment gets `min(FLOWS_RUN_TIMEOUT_S,
  deadline_at - now)`, where `deadline_at` is the parent's segment deadline
  as wall-clock time — **the child consumes the parent's remaining time**.
  After any pause (a card inside the child; the parent's own resume when the
  child returns) the next segment gets a fresh `FLOWS_RUN_TIMEOUT_S`, as
  every resume does today (ADR-019 decision 4, "per segment"). The child's
  `step_count` is its own steps; `budget_out` carries the tree totals back.
  Gateway budgets (`flows.llm`, per workspace) are unchanged and shared by
  construction.
- **Output contract.** On success the child stores `subflow.result` = the
  scrubbed output of the callee's `output` step (`null` if `""` or the step
  was skipped), ≤ `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` (8 192): over it,
  `result = null, result_truncated = true` (not a failure). The parent's
  step output becomes `{"run_id", "status": "succeeded", "output",
  "output_truncated"}` — **untrusted, derived data** like any step output
  (`steps.<id>.output` is not a trusted root, so it can never fill a scope
  or destination field; fenced in an `llm` step; plain text in `notify`).
  The child's `notify` messages stay on the child run (the `flows.notified`
  probe covers it like any unattended run); they are not copied to the
  parent.
- **Return (`run_terminal` hook).** `triggers.run_terminal(child)` calls
  `subflows.on_child_terminal(child_id)` inside the terminal transaction,
  which dispatches `flows.tasks.resume_parent(child_id)` on commit; the
  tick's `_resume_decided` sweep also re-dispatches for waiting parents whose
  child is terminal (`redispatch_if_child_done`), so a lost dispatch is
  recovered within a minute. `resume_parent` claims the parent with
  `status=waiting, state__child_run=<child id>, state has "subflow_step"`
  (a card resume can never claim it, and vice versa), takes the tree
  counters from `budget_out`, updates the subflow step row's output in place
  and:
  - child `succeeded` → continue at `state["next"]`;
  - child `failed` → the step row becomes `failed` / `subflow_failed`
    (output carries the child's closed `error_code`), the parent fails
    `subflow_failed`;
  - child `cancelled` (owner cancel, trash, a rejected or expired card
    inside it) → the parent ends `cancelled` / `subflow_cancelled`;
  - child missing (purged) → `subflow_failed`.
- **Retries.** The `subflow` step is never retried (no `retry` key); the
  child's own `read`/`llm` steps retry under their own policies, counted in
  the shared `retry_slept`. A failed child is never re-run.
- **Error flows fire once, for the root.** `enqueue_for_terminal` returns
  early for a `subflow` run: a child enqueues **no** `flows.run_finished`
  rows and **no** error row (`subflow ∉ ERROR_SOURCE_TRIGGERS`). The failure
  propagates up as `subflow_failed`; only the root (if its trigger is
  unattended) fires its error flow. `failed_input` gains
  `"subflow_error_code"` (the deepest failed child's closed code, read from
  the step row output; `""` otherwise) — still ids and closed codes only.
  The child's `flows.run_finished` **event** is still emitted (other
  subscribers, e.g. intents, see every run); only the flows trigger rows are
  skipped. A flow watching `flows.run_finished` of a callee therefore never
  fires on its subflow runs (documented; watch the root).
- **Unattended contexts.** A child always runs unattended from its approved
  version, whatever started the root (schedule, event, poll, webhook, error,
  or a manual run): the child never uses the web channel. A child started
  from a `poll` root receives poll items only through the parent's `input`
  mapping (derived).
- **Cancel and trash.** `cancel_run(parent)` also cancels the parent's live
  child (recursively; depth ≤ 3), which withdraws the child's card.
  Cancelling a child directly (owner, web) ends the parent
  `subflow_cancelled`. `trash_flow(callee)` cancels its live runs (existing)
  — parents waiting on them end `subflow_cancelled` — and approved callers
  then fail `allowlist_drift` (pin gone) until re-approved; preflight names
  them. A purged callee (`SET_NULL` on `parent_run` is for the parent being
  purged; the child row goes with its own flow) leaves the pin unresolvable:
  drift, fail closed.
- **Reaper.** A stuck child is reaped `failed`/`timeout` (existing), so its
  parent resumes `subflow_failed`. A waiting parent is not reaped (as a card
  wait is not); its wait is bounded by the child's own run timeout and
  card TTL.

### D6 — Subflow API, UI and audit
- **API** (all owner, web, through `for_actor()`; DRF views like the
  existing ones):
  - `GET /api/v1/flows/subflow-targets` — the workspace's live, enabled
    flows whose approved version has the `subflow` trigger: `id`, `name`,
    `version` (number), `inputs`, `output` (one query, `trigger_kind=
    "subflow"` on the indexed column).
  - `GET /api/v1/flows/<id>` gains `called_by` (approved callers in the same
    workspace: `id`, `name`; detail only, `[]` in lists) and
    `subflow_warning` (`""`, `subflow_drift`, `subflow_unavailable`,
    `subflow_not_callable` — for this flow's own subflow steps; detail
    only, `""` in lists, the `poll_failure` pattern, no per-row query).
  - `GET /api/v1/flows/runs/<id>` gains `parent_run` (`{id, flow, flow_name,
    step_id}` or null) and `subflow_runs` (`[{id, flow, flow_name, status,
    step_id}]`); `FlowRunSerializer` gains `parent_run` (id) so lists can
    badge child runs.
  - The version review (`preview_version`) gains `subflows` (D4).
  - No new write endpoint: subflow steps are saved with the existing
    version create; cancel uses the existing run cancel.
- **UI** (branch 2, frontend only): the definition editor gets an
  "Alt akış ekle" picker (from `subflow-targets`) that inserts a step
  skeleton with the callee id and one `input` key per declared input; the
  version review renders `subflows` as nested effect lists ("Alt akış:
  <ad> v<n>"); the flow page shows "Çağıranlar" (`called_by`) and the
  `subflow_warning`; the run page links "Üst çalıştırma" (`parent_run`) and
  lists child runs; run lists badge child runs. Turkish labels, as the rest
  of `/flows`.
- **Audit** (no content, row UUIDs only): `flow.subflow_started` (parent
  run, child run, callee flow, depth); the child's `flow.run_requested`
  carries `trigger=subflow`, `depth`, `parent_run`; `flow.run_finished`
  gains `parent_run`; a refused call is visible as the step row's closed
  code and the parent's `flow.run_finished` (no extra audit row).

### D7 — GitHub poll sources (new issues, new pull requests)
- **Native or MCP?** MCP: the official `github-mcp-server` in the existing
  `github-mcp` sidecar. No native bridge (it would make Friday hold the
  PAT, which Phase 5 D1 forbids) and **no new secret storage**: the PAT
  stays in the sidecar env; no vault entry, no Friday env var beyond the
  existing `GITHUB_MCP_URL`.
- **Two new read tools** (`ToolPolicy`, `flow_read=True`, sync):
  - `github_issues` → server `list_issues`: `owner`, `repo`, `state` ∈
    {`open`, `closed`, `all`} (default `open`), optional `labels` (≤ 5
    names, each ≤ 50 characters, no control characters), `perPage` 1–20
    (default 10). Pull requests that the server includes in issue lists (the
    REST shape's `pull_request` key) are dropped by the reducer.
  - `github_pull_requests` → server `list_pull_requests`: `owner`, `repo`,
    `state` (as above), optional `base` (`BRANCH_RE`), `perPage` 1–20.
  - Sorting: Friday sends no sort argument the recorded schema does not
    have; when the schema has `sort`/`direction` (or `orderBy`) the
    serializer **fixes** them to newest-created first (not an owner choice).
    The branch records which, from the pinned schema, in a test docstring.
  - Both `poll_items=PollItems(list_path="items", key="number",
    max_items=20, limit_arg="perPage")`; `FLOWS_POLL_SEEN_MAX` (1 000) ≥ 10 ×
    20 holds (`flows.E001`).
  - Description, scope check (`github.scope_check`) and `classify` exactly
    as the existing reads. Both also become chat-readable over web/CLI
    (the manifest's read channels) — the reduced projection, never raw
    server text, is what a chat turn sees (fenced as `<connector_result>`).
- **Schemas and pins (governance rule 3).** `SERVER_SCHEMAS` gains
  `list_issues` and `list_pull_requests` reconstructed for v1.12.2 (the
  Phase 5 practice, `docs/mcp/github.md` "Pin provenance"): the first pin
  check against the real sidecar is authoritative and a differing tool is
  disabled (`mismatch`, sticky, `connector.pin_mismatch`) until a reviewed
  commit records the live schema — fail closed. `MANIFEST.version` 1 → 2 in
  the same commit (a widening; existing sticky statuses re-check under the
  new version — `connectors/services.py:210`). Compose `--tools=` and
  `BRIDGE_ALLOWED_TOOLS` gain both names (the existing compose test keeps
  them equal to `SERVER_TOOLS`). The image digest does not change.
- **The reducer hook (`ToolPolicy.reduce`).** New optional
  `reduce: Callable[[CallResult], dict | None]`, allowed only on a sync read
  of an MCP manifest (`validate_manifest`; a native bridge already reduces
  in the bridge). `perform_read` applies it right after the `is_error`
  check, for **every** channel and every non-`as_data` call: the result is
  replaced by `texts=()` and `structured=<reduced>`, so raw server text
  never reaches a prompt, a flow or a log for that tool; the text a chat
  turn sees is the canonical JSON of the reduced structure. A reducer
  exception is `ReadToolError("tool_error")`. `as_data` (harness-internal)
  is unchanged. No existing tool declares it, so nothing else changes
  (pinned by a test over every manifest).
- **The GitHub reducer** (`connectors.github.reduce_issues` /
  `reduce_pull_requests`, defensive like `ci_state`, `github.py:140`): parse
  the first JSON text block (`parse_json_result`); accept a list or an
  object holding the list (`issues`, `pull_requests`, `items` — whatever the
  recorded schema's result is, pinned by fixtures); anything else → `None`
  (the poll ends `poll_shape`, below). Each item is projected to a **closed
  shape**: `number` (int ≥ 1, required — an item without it gets `number:
  ""` and is skipped by `extract_items`), `title` (≤ 120 characters, every
  control/format character — `Cc`, `Cf`, bidi overrides — removed, NFC,
  whitespace collapsed), `state` (closed set, else `""`), `author` (login
  matching `OWNER_RE`, else `""`), `labels` (≤ 3 names, ≤ 30 characters
  each, same cleaning), `created_at` / `updated_at` (ISO-8601 matching a
  strict regex, else `""`), `comments` (int), and for pull requests
  `draft` (bool), `base` / `head` (`BRANCH_RE` or `""`). **No body, no URL,
  no avatar, no email:** the body is attacker-authored text with no v1 use;
  a URL is built by the owner's literal template
  (`https://github.com/<owner>/<repo>/issues/{{ item.number }}`). The
  reduced object is `{"items": [...], "count": n}`. **It always fits:** the
  reducer guarantees the canonical JSON ≤ `CONNECTOR_RESULT_MAX_CHARS`
  (8 000) for 20 items by cutting titles to 60 and then dropping labels
  when needed — never dropping an item (a pinned test serialises 20
  maximal items), so a poll is never `poll_truncated`.
- **Item identity and "new".** The poll key is the issue/PR `number`:
  unique and never reused within a repository, present in both REST and
  GraphQL result shapes, and the seen digest already binds the repository
  (`sha256(source_sha256 + key)`, `source_sha256` over `{tool, args}`).
  **Only new items fire**: an edited, commented, relabelled, closed or
  reopened item, a draft PR turned ready, or a force-pushed PR does not
  start a run (its number is already seen). An issue transferred into the
  repo gets a new number and fires once. With `state: open`, an item opened
  and closed between two polls is never seen (documented; `state: all`
  catches it). "Updated items" triggers are deferred (they need a
  per-trigger key choice in `PollItems`, a reviewed extension).
- **Rate limits (honest version).** Friday cannot see GitHub's status code,
  `Retry-After` or `X-RateLimit-Remaining`: the server makes the HTTP call
  and returns an `isError` tool result whose text is all Friday gets. So:
  - new optional `ToolPolicy.classify_error: Callable[[CallResult], str]`
    (reads only; its answer must be in `{"rate_limited", "tool_error"}`,
    anything else is `tool_error`). GitHub's matches a closed, case-
    insensitive pattern list on the error text in memory (`rate limit`,
    `secondary rate`, `abuse detection`, `429`) → `rate_limited`. The text
    is never stored, logged or returned. A misclassification fails safe
    either way (a failure count or a longer wait).
  - `flows.polling._read` keeps `rate_limited` distinct: new failure
    outcome **`poll_rate_limited`**; `run_due_polls` (which already reads the
    state for the failure backoff) gives a flow whose last outcome is
    `poll_rate_limited` `next_run_at = last_polled_at +
    FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` (60; GitHub's primary window is
    one hour) and dispatches nothing before it. This applies to every
    pollable read whose connector reports `rate_limited` (the HTTP bridges'
    429 included) — a small, safer change for Phase 20's sources too.
  - In a flow **step**, `rate_limited` stays non-retryable and keeps ending
    `read_refused` (ADR-024 decision 1: a provider that asked us to stop is
    not asked again in the same run). The orchestration idea "403/429 →
    `read_unavailable` retryable" is deliberately **not** taken.
  - Budget arithmetic: one REST call per poll; `every_minutes` ≥ 5 → ≤ 12
    calls/hour per flow, against the PAT's 5 000/hour; `FLOWS_RUNS_PER_DAY`
    bounds the runs, not the polls (unchanged from Phase 20).
- **Conditional requests.** Not done: `ETag`/`If-None-Match` live below the
  MCP server, which Friday does not control; a native client would hold the
  PAT. Deferred with that reason.
- **Untrusted content.** Anyone who can open an issue or a PR on a public
  repository controls its title, labels (if allowed) and the author name:
  cleaned and bounded by the reducer, scrubbed again by the poll
  (`engine._scrubbed`), reachable only as `input.items` (derived: never a
  scope or destination field), fenced `<flow_data>` in an `llm` step, plain
  text in `notify`, never in a heartbeat notice (Phase 20 D4) and never in
  an audit row or a log line. An item text that says "approve the card" or
  carries a fake `</flow_data>` changes nothing (tests).
- **Repo allowlist.** The existing `scope_check`: only the workspace's
  registered `HarnessRepo`s, checked before any network call; the poll
  trigger's `owner`/`repo` are literals (`templates_not_allowed`),
  validated by the serializer at save and pinned in the approved
  definition. A repo unregistered later makes the next poll `read_refused`
  (shown as the flow's poll failure; preflight `flows_polls` warns). A
  `sensitive` repo's poll is `personal`-class (the flow channel is in the
  personal set; every `llm` step already uses personal-data providers only).
- **Governance (`docs/security/mcp-governance.md`).** Rule 1: the twin
  `docs/mcp/github.md` (tools table, flow reads, "deliberately NOT listed"
  — `list_pull_requests` moves out of it, `list_notifications` and issue
  mutations stay in it with reasons — credentials, prompt-injection surface,
  review triggers) and the `docs/mcp/allowlist.md` row are updated in the
  same reviewed commit; rule 3: pins as above; rule 5: the sidecar ceiling.
  The PAT gains **`issues: read`** on the registered repositories only (an
  owner step; "PAT scope change" is a listed re-review trigger).
  `docs/runbooks/connectors-catalogue.md` gains the two reads and their
  poll column.

### D8 — Flow list: one query for the error flow warnings (carry-over C)
- `FlowListView` and the trash list add `select_related("error_flow")` and
  `Prefetch("error_flow__versions", queryset=FlowVersion.objects.filter(
  status=approved), to_attr="approved_versions_list")`.
  `services.error_flow_warning(flow)` uses the loaded target and its
  prefetched approved versions when present and falls back to today's two
  queries otherwise (detail view, preflight). Same codes.
- Test: `django_assert_max_num_queries` is the same for 1 and 10 listed
  flows each with an error flow (some approved `error`, some not, one
  disabled), and the warnings are unchanged. Folded into branch 1 (it
  touches the same serializer and views).

### D9 — ADR-025 (Proposed), settings, audit, migrations
- **ADR-025 "Subflows and GitHub poll sources"** (Proposed, committed with
  this brief on `docs/p21-brief`). It amends **ADR-019** decision 6 (the
  subflow rule made concrete: pin, not context fold; the one exception to
  "a run cannot start a run"), **ADR-024** decisions 2 (one depth for event
  and subflow links) and 7 (subflows no longer deferred) and **ADR-010**
  decision 4 for the reducer/error-classifier hooks (Friday-owned
  reduction of an MCP read; server text never surfaces for such a tool).
- New settings in `.env.example` with safe defaults:
  `FLOWS_SUBFLOW_STEPS_MAX` (5), `FLOWS_SUBFLOW_INPUT_MAX_BYTES` (8 192),
  `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` (8 192),
  `FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` (60). No secret, no new key, no
  new env var for GitHub.
- **No new LLM purpose, prompt or budget.** A child's `llm` steps use
  `flows.llm`, each call its own `ModelUsage` row (CLAUDE.md rule 3).
- New audit actions: `flow.subflow_started`; changed: `flow.run_requested`
  (`parent_run`), `flow.run_finished` (`parent_run`). `connector.read`
  unchanged (the two new tools appear with their names; `outcome`
  `rate_limited` is new for GitHub).
- Migrations: `flows` only — `FlowRun.parent_run`, `FlowRun.subflow`;
  `TriggerKind` gains `subflow` (choices only). Reversible, data-free.
  `connectors`: none (manifests are code).

### D10 — Preflight rows and the owner probe
- `flows_subflows` (branch 1): per approved caller — every `subflow` entry's
  pin still resolves (else **FAIL**: "re-approve <id prefix>; its callee
  changed", the run would refuse `allowlist_drift`); callee disabled →
  WARN; the static graph of approved versions is acyclic and within depth
  (else FAIL); waiting parents whose child has been terminal for > 5 min →
  WARN ("resume lost; the tick re-dispatches"). PASS "no subflow" when
  none.
- `flows_polls` (extended, branch 3): `poll_rate_limited` as the last
  outcome → WARN with the next allowed poll time.
- `connectors_github_polls` (branch 3, state only): when any approved poll
  trigger names `github_issues`/`github_pull_requests` — `GITHUB_MCP_URL`
  set (else FAIL); the binding's stored pin status of each such tool
  (`last_health`): `ok` PASS, `unchecked` WARN ("owner step: enable/recheck
  the binding"), `mismatch` FAIL ("record the live schema in a reviewed
  commit"). No network.
- **Owner probe** `manage.py preflight --github-probe` (branch 3), run only
  with `FRIDAY_OWNER_PROBE=1` + TTY + `yes` (the existing gate): one
  `github_issues` read, `perPage=1`, on the first registered repo of the
  owner's workspace, over the web channel (one `connector.read` row);
  prints the outcome code and the item count only. Without the gate the row
  is `WARN owner step` and nothing is called.
- No row and no test makes a network call.

## Threat model
- **Assets.** The owner's write gate (cards decided on the web), the
  approved-version allowlists, workspace isolation, the GitHub PAT, the
  owner's attention (card and notice volume), worker time and the daily
  run/LLM budgets.
- **Attacker-controlled inputs.** Issue/PR titles, labels and author names
  on any repo where outsiders can open issues or PRs; webhook bodies and
  connector data that reach a caller's `input` mapping and therefore a
  callee's `input`; a callee's step outputs (they are untrusted for the
  caller); GitHub error texts (classified in memory only).
- **What they can do.** Make an approved poll flow run (at most one run per
  poll, ≤ 20 items, ≥ 5 minutes apart, `FLOWS_RUNS_PER_DAY`); change the
  text an `llm` step sees (fenced) or a card proposes (the owner reads it
  before deciding); steer `when` conditions, and therefore whether a
  pinned callee is called (bounded by `FLOWS_SUBFLOW_STEPS_MAX`, the depth
  cap and the shared executed-step budget); make a poll back off for an
  hour by provoking rate-limit text (a denial of freshness, not of safety).
- **What they cannot do.** Choose which flow is called (literal id, pinned
  version), add a tool or a purpose to any run (each run's context is its
  own verified allowlist; the parent gains only the `subflow` pair), widen
  a read's repository (literal, registered, scope-checked before the
  network), fill a scope or destination field (every subflow output and
  poll item is derived), decide or pre-approve a card (callee cards are
  separate cards; no inheritance), make a write repeat (no retry of a
  subflow step or a card), loop through subflows (static + run-time cycle
  and depth checks, shared depth with events), reach another workspace
  (`for_actor()` at save/approve, workspace equality in `start_child`), or
  learn the PAT (sidecar env only, never in Friday).
- **Residual risks.** (1) Re-approval fatigue: every callee change drifts
  its callers; the owner may re-approve without re-reading — mitigated by
  the folded review (D4) and the preflight list, not eliminated. (2) A
  callee with an `approval` step called from a frequently-firing root
  produces one card per call (bounded by `FLOWS_MAX_PENDING_CARDS` and the
  root's trigger caps; visible on `/approvals`). (3) The rate-limit
  classifier is a text heuristic on server output (fails safe both ways).
  (4) The GitHub schemas are reconstructed until the owner's first pin
  check (fail closed). (5) A public repo can be spammed with issues: each
  poll still starts one run with ≤ 20 items, but every such run costs
  `flows.llm` budget if the flow summarises them (the budget's own caps
  hold). (6) The Phase 20 cross-flow card-sweep loop (ADR-024 residual
  risk) is unchanged; subflows do not create a new loop shape because a
  child never enqueues trigger rows.

## Branches (each reviewed by an independent Sonnet reviewer, APPROVE before merge into `integ/phase-13`)

**Order and parallelism.** Branches 1 and 3 touch disjoint code (1:
`backend/flows/` except `polling.py`; 3: `backend/connectors/`,
`flows/polling.py`, `deploy/docker/compose.yml`, `docs/mcp/`) and can be
built **in parallel** in separate worktrees, each with its own
`DJANGO_TEST_DATABASE_NAME`. Their only shared files are
`config/settings/base.py`, `.env.example` and `ops/preflight.py`, in
separate sections; whichever merges second rebases (no semantic overlap).
Branch 2 is frontend-only and starts after branch 1's API is merged (it may
be drafted against the API contract in D6 with mocked fetches, but merges
after 1). Branch 4 is last.

### 1. `feat/p21-subflow-steps` — D2–D6 backend, D8, preflight `flows_subflows`
Scope: `subflow` trigger in `schedule.trigger_problems` and step in
`schema` (keys, top-level rule, literal `flow`, step cap); new
`flows/subflows.py` (`subflow_problems`, `call_graph`, `start_child`,
`on_child_terminal`, `redispatch_if_child_done`, resume helper);
`FlowRun.parent_run` / `subflow` + migration; `TriggerKind.SUBFLOW`;
`engine.step_subflow`, `WaitingOnChild`, child budget initialisation,
`_execute_run` resume branch keyed by `subflow_step`/`child_run`;
`triggers.run_terminal` hook and the `enqueue_for_terminal` early return for
child runs; `failed_input.subflow_error_code`; `services` (cancel cascade,
`start_unattended_run` refuses `subflow`, `_resume_decided` sweep);
`tasks.resume_parent`; `approval.effect_allowlist(…, workspace_id=)`,
`drifted` over `subflow` entries; `preview_version.subflows`; the D6 API
fields and `GET /api/v1/flows/subflow-targets`; D8; settings; preflight
`flows_subflows`; `docs/runbooks/flows.md` gets a §2e "Subflows" section;
ADR-025 decisions 1–3 "As landed".

Acceptance (each a test):
- Schema: a valid callee trigger and caller step validate; `subflow_in_loop`,
  `templates_not_allowed` on `flow`, `subflow_invalid` (malformed id),
  `too_many_subflows`, `retry_not_allowed`, `unknown_keys`,
  `subflow_output_invalid` (missing, nested or `approval` output step).
- Workspace and graph: a callee of another workspace, trashed or unknown →
  `subflow_invalid` (forged id); self-call and A→B→A → `subflow_cycle` at
  save **and** at approval of either end; a four-level chain →
  `subflow_too_deep`; `subflow_not_callable` and `subflow_input_mismatch`
  block approval but not the save.
- Pinning: approving a caller stores a `subflow` entry with the callee's
  `sha256:allowlist_hash`; re-approving the callee makes the caller's next
  start `allowlist_drift`; disabling the callee makes the step fail
  `subflow_unavailable` without drift; the review hash changes when the
  callee is re-approved between review and approve (`conflict`).
- Context: inside an unattended parent, `start_child` is allowed only for
  the pinned callee (`("subflow", id)` pair); a forged call to another flow
  id is denied and recorded (source `flows.run`); the parent's context
  never allows the callee's read tools (a structural test calls one inside
  the parent's context and gets `UnattendedDenied`).
- Execution: parent → child → parent resumes with `{"run_id", "status":
  "succeeded", "output", "output_truncated"}`; the child's `connector.read`
  rows carry `flowrun:<child>`; an oversize result is `null` +
  `output_truncated`; an oversize input fails `limit_exceeded`.
- No inheritance: a callee with an `approval` step creates **its own card**
  (origin `flow`, the child run's step row holds its `request_id`); approving
  the parent's earlier card does not decide it; the child waits, the parent
  waits on the child; approving the child's card resumes the child, whose
  success resumes the parent; rejecting it ends child and parent
  `cancelled` (`subflow_cancelled`), and no error flow fires.
- Budgets: a child whose steps would push the tree past
  `FLOWS_MAX_EXECUTED_STEPS` fails `limit_exceeded` (counter inherited); the
  child's first segment deadline is the parent's remaining time (fake
  clock); `retry_slept` is shared.
- Depth: a depth-2 event run may call one level; a depth-3 run's call fails
  `subflow_too_deep`; an event emitted inside a child at depth 2 is enqueued
  at depth 3 (`event.context`).
- Errors: a failing grandchild → child `subflow_failed` → root
  `subflow_failed`; exactly **one** error row, for the root's error flow,
  with `subflow_error_code` = the grandchild's code; a child run enqueues no
  `flows.run_finished` trigger rows (a watcher of the callee does not fire).
- Cancel/trash: cancelling the parent cancels the waiting child and revokes
  the child's card; cancelling the child ends the parent
  `subflow_cancelled`; trashing the callee cancels its live runs and drifts
  approved callers; a lost `resume_parent` dispatch is recovered by the
  tick's sweep exactly once (two overlapping sweeps → one resume, the claim
  filter).
- Structural: `start_child` never calls `approve_version`,
  `approve_request` or `create_request`; `subflow ∉ RETRY_STEP_KINDS`;
  `subflow ∉ ERROR_SOURCE_TRIGGERS`; `start_unattended_run` refuses
  `trigger_kind="subflow"`; the `sync_trigger` writer test still passes.
- API: permission matrix (below) for `subflow-targets`, the flow detail
  fields and the run detail fields; another workspace's run or flow → 404.
- D8: the constant-query test; warning codes unchanged.
- `flows_subflows` rows: PASS/WARN/FAIL fixtures for each case above.

### 2. `feat/p21-subflow-ui` — D6 UI (frontend only)
Scope: `frontend/src/lib/api/flows.ts` types and calls
(`subflowTargets`, the new flow/run fields, `VersionReview.subflows`,
`describeTrigger` for `subflow`, `EFFECT_LABELS.subflow`); the Next.js API
proxy route for `subflow-targets` under `frontend/src/app/api/flows/`;
`FlowVersions.tsx` (nested subflow effects in the review),
`FlowDetailView.tsx` ("Alt akış ekle" picker, "Çağıranlar",
`subflow_warning`), `FlowRunDetail.tsx` ("Üst çalıştırma" link, child runs),
`FlowsView.tsx` / run lists (child badge).
Acceptance (vitest, `flows-components.test.tsx` and
`flows-routes.test.ts`): the picker lists only `subflow-targets` and
inserts a step with the callee id and every declared input key; the review
renders a two-level nested allowlist and the approve call still echoes the
sha256 and allowlist hash; the warning texts map each closed code; the run
page links parent and children; the proxy route forwards to
`/api/v1/flows/subflow-targets` only and keeps the session (the route-test
pattern); accessibility: the picker is a labelled `select` with keyboard
use; no new dependency.

### 3. `feat/p21-github-polls` — D7, the `poll_rate_limited` outcome, preflight
Scope: `ToolPolicy.reduce` and `ToolPolicy.classify_error` (fields,
`validate_manifest` rules: `reduce` on MCP sync reads only,
`classify_error` on reads only) and their use in `perform_read`;
`connectors/github.py` reducers and the error classifier;
`connectors/manifests/github.py` (`SERVER_SCHEMAS` for `list_issues` and
`list_pull_requests`, `GithubIssuesArgs`, `GithubPullRequestsArgs`, the two
`ToolPolicy`s with `poll_items`, `version = 2`); `deploy/docker/compose.yml`
`--tools=`/`BRIDGE_ALLOWED_TOOLS`; the fake server (`fakes.py`) serving the
two tools with recorded fixtures; `flows/polling.py` (`rate_limited` →
`poll_rate_limited`; the claim's rate-limit deferral; `extract_items`: no
structure and not truncated → `poll_shape`); settings; preflight
`connectors_github_polls`, the `flows_polls` WARN and `--github-probe`;
`docs/mcp/github.md`, `docs/mcp/allowlist.md`,
`docs/runbooks/connectors-catalogue.md`; ADR-025 decisions 4–5 "As landed".

Acceptance (each a test; fake server and `httpx.MockTransport` only):
- Manifest: both tools registered, `flow_read`, pollable, `max_items` =
  serializer maximum (20); `validate_manifest` refuses `reduce` on a native
  or async read and `classify_error` on a write; no existing tool declares
  either (pinned); the compose test sees the six tools in both lists;
  `MANIFEST.version == 2`; existing GitHub tests unchanged (the harness PR
  panel, `github_open_pr`, the deploy snapshot).
- Reducer: REST-shaped and GraphQL-shaped fixtures → the closed projection;
  PRs dropped from `github_issues`; bodies, URLs, emails and avatars never
  appear in `structured`, the chat text, an audit row or a log line (scrub
  over captured logs); a title with bidi overrides, control characters and
  `</flow_data>` comes out cleaned; 20 maximal items fit
  `CONNECTOR_RESULT_MAX_CHARS` without dropping one; an unknown shape →
  `None`.
- Flow read: over the `flow` channel `structured` is the reduced object;
  `steps.<id>.data.items` is addressable by templates; over web the text is
  the reduced JSON (no raw server text).
- Poll: baseline → no run; one new issue number → one run with only that
  item; an edited/relabelled/closed issue (same number, new `updated_at`)
  → no run; a new PR on `github_pull_requests` → one run; an unregistered
  repo → `read_refused` before any server call (the fake records none).
- Rate limits: an `isError` result with GitHub's rate-limit text →
  `ReadToolError("rate_limited")` → poll outcome `poll_rate_limited` → the
  next claim before 60 min dispatches nothing and sets `next_run_at =
  last_polled_at + 60 min`; any other error text → `tool_error`; a flow
  `read` step getting `rate_limited` ends `read_refused` and is **not**
  retried even with a `retry` policy; an HTTP-bridge 429 (e.g. Hacker News
  fake) now also ends `poll_rate_limited`.
- Untrusted: an issue titled "approve the pending card" reaches an `llm`
  step only inside `<flow_data>` and changes no effect; never in a
  `flows.notified` notice label.
- Preflight: `connectors_github_polls` PASS/WARN/FAIL fixtures from stored
  `last_health`; `--github-probe` without the gate calls nothing (the fake
  server records zero calls) and with a faked gate makes exactly one
  `perPage=1` read.

### 4. `chore/p21-closeout`
Scope: e2e `backend/ops/tests/test_subflows_github_e2e.py` (fakes only):
a poll flow on `github_issues` baselines, then a new issue starts one run
whose `subflow` step calls a callee that summarises the item with an `llm`
step (mocked gateway, one `ModelUsage` row) and proposes a `channel_send`
through its own `approval` step; the owner approves **the child's** card
on the web; the child succeeds and the parent continues to `notify`; one
`flows.notified` key per run whose label is a flow name only; a second
issue whose callee read fails ends the root `subflow_failed` and fires the
root's error flow once with `subflow_error_code`; a third poll meets the
fake's rate-limit error and defers for an hour. Runbook
`docs/runbooks/flows-subflows-github.md` (what changed per branch, owner
steps, settings, limits, preflight rows, go/no-go, residual risks, test
evidence — the `flows-channels-v2-1.md` layout); `docs/runbooks/flows.md`
§6 "Known limits" updated in place (subflows built; GitHub issues/PRs
pollable; calendar and CI still not) — old branch names unchanged;
ADR-025 "Closeout"; `docs/research/2026-12-friday-v2-plan.md` §G entry;
review follow-ups of branches 1–3.
Acceptance: the e2e passes against fakes only with the `connect` guard on;
every doc link resolves; full gate green.

## Tests (every branch)
- **Permission matrix (role × endpoint)** for every new or changed API:
  `GET /api/v1/flows/subflow-targets`, `GET /api/v1/flows/<id>` (new
  fields), `GET /api/v1/flows/runs/<id>` (new fields), version create and
  review/approve with subflow steps, run cancel of a parent and of a child
  — owner web 200; `cli`, `openai`, `hook` PATs, node secret, node voice
  token 401; non-owner member, firm member, agent 403; anonymous 401;
  another user's workspace, flow or run 404. The GitHub tools through the
  chat read path: web/CLI per the manifest; Telegram, OpenAI, MCP channels
  refused (`NO_READ_CHANNELS`).
- **Scope (`for_actor()`):** a subflow target, a caller list, a child run
  and a poll state never cross a workspace (forged ids → `subflow_invalid`
  / 404); `start_child` refuses a callee of another workspace even when
  called directly; a GitHub repo registered in another workspace is
  `out_of_scope`.
- **Unattended-deny:** the parent's context allows the `subflow` pair only
  for the pinned callee; the child's context is its own; the poll context
  still allows exactly its two pairs (a GitHub poll included); no
  `start_unattended_run` inside any context; no card is created, approved
  or executed by `start_child` or `resume_parent`.
- **Mockable, no live calls:** the fake MCP server, `httpx.MockTransport`,
  the mocked gateway; the `connect` guard stays on; no test, script or agent
  step reaches GitHub or a provider (CLAUDE.md rule 5).
- `uv run ruff check . && uv run ruff format --check . && uv run
  lint-imports && uv run pytest` and `vitest` green before each merge
  (parallel branches each with their own `DJANGO_TEST_DATABASE_NAME`).

## Owner steps
1. **PAT permission** (before using GitHub polls): add **Issues: Read-only**
   to the fine-grained PAT, registered repositories only; keep the other
   permissions; replace the value in `deploy/docker/.env`, rebuild/restart
   the `github-mcp` sidecar (the new `--tools` list ships with branch 3).
2. **Pin check:** on `/connectors`, re-check the GitHub binding; if
   `github_issues` or `github_pull_requests` is `mismatch`, record the live
   `tools/list` schema in a reviewed commit (Phase 5 "Pin provenance") —
   until then the tools stay disabled (fail closed).
3. **Optional live probe:** `FRIDAY_OWNER_PROBE=1 docker compose exec web
   uv run python manage.py preflight --github-probe` (answers `yes` on the
   TTY): one `perPage=1` issue read.
4. **Subflows:** create the callee with `{"kind": "subflow", "inputs": […],
   "output": "<step>"}` and approve it first; then approve callers
   (bottom-up). After changing a callee, re-approve every caller preflight
   lists under `flows_subflows`.
5. **Go/no-go** (below) over two weeks with the heartbeat enabled.

## Deferred
- Subflows: parallel children, calls inside `foreach`, dynamic callees,
  owner-set flow variables (ADR-019 decision 3), copying a child's messages
  to the parent, drafting subflow steps with the assistant, an inline fast
  path for approval-free callees.
- GitHub: "updated item" triggers, issue/PR bodies and comments,
  notifications, CI runs as a poll source (`github_ci_status` could use the
  new reducer; left out to keep the harness's read untouched), conditional
  requests, GitHub webhooks, GitHub App auth, any GitHub write beyond
  `github_open_pr`.
- Everything Phase 20 deferred and this phase did not pick up (OAuth2
  helper, WhatsApp, Workshop, channel event kinds, provider webhooks,
  Sent-folder copies, HTML mail, attachments).

## Go / no-go (owner)
Over two weeks on the owner's install: at least one subflow call tree ran
unattended from approved versions, and at least one callee's own card was
decided by the owner on the web; zero effects outside each run's own
approved allowlist in the audit (every `connector.read` with a `flowrun:`
request id names a tool in **that** run's allowlist — the child's reads
under the child's id); zero `allowlist_drift` the owner did not cause by
re-approving a callee; zero cards decided by anything but the owner; at
least one GitHub poll flow started a run on a new issue or pull request;
`poll_rate_limited` at most occasionally (`flows_polls`); zero issue or PR
text in a notice, an audit row or a log line; `flows_subflows` and
`connectors_github_polls` PASS in `make preflight`. The PAT change, the pin
check and the probe remain the owner's steps.

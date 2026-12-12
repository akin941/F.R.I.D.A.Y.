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
landed" note to the decision it implements. Revised 2026-12-11 after an
independent review (REVISE: 1 blocker, 3 major, 8 minor; every finding
re-checked against the code): dispatch outside every unattended context
(the Celery publish guard), loop shape and `self_card` through callees,
the real semantics of a windowed GitHub list, transitive drift, the
wait-path holes, the concurrent-approval lock, and the GraphQL/REST shapes
of the two GitHub tools with the expected version-3 follow-up.

Status (2026-12-11): **Complete.** All branches are merged (or, for the
closeout, proposed for merge) on `integ/phase-13` after independent
review: the brief `docs/p21-brief` (merge `3ef0b928`), 1
`feat/p21-subflow-steps` (`2d7baf10`: the `subflow` trigger and step,
`flows.subflows`, pins and transitive drift, child runs in their own
context, shared budgets, the root's error flow with `subflow_error_code`,
D8's one-query list, `flows_subflows`), 3 `feat/p21-github-polls`
(`7ca25d59`: `github_issues` / `github_pull_requests` with reconstructed
pins in manifest version 2, the Friday-owned reducer and error classifier,
`poll_rate_limited`, the created-at guard, `connectors_github_polls`, the
`flows_polls` rate-limit WARN, `--github-probe`), 2 `feat/p21-subflow-ui`
(`ec10b44a`: the callee picker, called-by, the nested review, run links;
the wait-staleness, targets-filter and run-finished-once follow-ups) and 4
`chore/p21-closeout` (the e2e `ops/tests/test_subflows_github_e2e.py`; the
review minors -- the tick backfills a missing `flow.run_finished` row,
both parks stamp the park time, a reaped run's `timeout` stands over a
late worker; runbook `docs/runbooks/flows-subflows-github.md`; the "Known
limits" of `docs/runbooks/flows.md`). Deferred: unchanged (see Deferred
below). The PAT permission, the sidecar rebuild, the pin check and the
expected version-3 schema commit, the probe and the two-week go/no-go
remain the owner's steps.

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
| Call graph, start, resume, pin, dispatch-after, sweep (new module) | `flows.subflows` | `flows.engine`, `flows.services`, `flows.triggers` (loop shape, `self_card`), `flows.tasks` (after `engine.execute` returns; the tick) |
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
  **Concurrent approvals:** two approvals in one workspace could each pass
  the graph check against the other's old edges (A→B and B→A approved at
  the same moment). `create_version` and `approve_version` therefore take a
  transaction-scoped advisory lock `pg_advisory_xact_lock(key("flows-graph:
  <workspace id>"))` **before** the flow row lock, and build the graph under
  it (an advisory key, not the workspace row: `start_unattended_run` locks
  workspace then flow, `approve_version` flow first, so the workspace row
  would invite a lock-order deadlock). `approve_version` today opens its
  transaction with `Flow.objects.select_for_update()` (`services.py:273`–
  `:274`); branch 1 **reorders** it so the advisory lock is the first
  statement inside the `atomic()` block, before that row lock (same in
  `create_version`). Test: two connections approving the
  two halves of a cycle (`transaction=True`, real Postgres) → exactly one
  succeeds, the other is refused `subflow_cycle`. The run-time chain check
  below stays the backstop.
- **Run time (defence in depth).** Before creating a child,
  `start_child` walks the `parent_run` chain (≤ 3 indexed lookups) and
  refuses with the step code `subflow_cycle` if the callee's flow id is the
  current flow or any ancestor's, and `subflow_too_deep` if the child's
  depth would exceed the cap. Because every caller pins its callee's exact
  version (D4), a cycle can only appear at run time through a version that
  the static check would have refused; the run-time check is the backstop.
- **Loop shape follows the call graph.** Today `event_trigger_problems`
  (`triggers.py:124`) refuses `loop_shape` only when the flow's **own**
  steps contain an `approval` step (`uses_kind`, which does not descend into
  callees), and the drain's `_is_self_card` (`triggers.py:546`) matches only
  `run__flow_id == row.flow_id`. With subflows that leaves a loop: caller C
  watches `approvals.decided` with `decision=expired` (or unconditioned) and
  calls callee K, which has an `approval` step; K's card (created by the
  **child** run) expires in the beat sweep, C fires again, calls K, a new
  card — one card per lap. Fixes, both in branch 1:
  (a) `loop_shape` uses `subflows.tree_uses_kind(definition, "approval", *,
  workspace_id)`: the flow's own steps **or** any callee's approved version,
  recursively over the call graph (≤ 3 levels). Checked at `create_version`
  and approval of the caller; a callee that later gains an `approval` step
  is a new approved version, which drifts every caller (D4), and the
  caller's re-approval runs the check again — so the shape cannot be
  reached without a refused approval.
  (b) `_is_self_card` follows the card's run up the `parent_run` chain
  (≤ 3 hops): an expired card created by a child run whose **root** (or any
  ancestor) is `row.flow_id` is dropped `self_card` and audited, like a card
  of the flow's own run.
  Tests: C (expired-watching, no own approval step) calling K (with an
  approval step) is refused `loop_shape` at save and at approval; K gaining
  an approval step drifts C and C's re-approval is refused `loop_shape`; an
  expired-card row for a grandchild's card that reaches the drain directly
  (inserted in the test) is dropped `self_card`.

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
  `subflow` entries (and therefore the callee pins), so a callee approved
  **with a changed definition or allowlist** between review and approve is
  a `conflict` (an identical re-approval leaves the pin, and the hash,
  unchanged).
- **Drift.** `approval.drifted(stored)` also recomputes each `subflow`
  entry's fingerprint; a mismatch (the callee's approved version now has a
  **different definition** or a different stored allowlist, or it was
  retired, trashed or purged) is drift, so the caller's next start fails
  `allowlist_drift` (existing code path, `verified_allowlist`) until the
  owner re-approves the caller. The pin is content-addressed
  (`definition_sha256` hashes only the definition, `schema.py:266`):
  re-approving a callee with a **byte-identical** definition and allowlist
  is not drift — the callee's behaviour is the same — and the tests use a
  changed definition to provoke drift. **Re-approval is bottom-up**: a
  callee approved with another definition drifts every approved caller
  (preflight `flows_subflows` lists them, the flow page shows
  `subflow_warning`). A disabled-but-approved callee is **not** drift (the
  pin holds); the step fails `subflow_unavailable` at run time.
- **Drift is transitive.** The pin covers the callee's definition and its
  stored allowlist, not the **live** specs of the callee's read tools or the
  callee's own callees. So drift recurses — but **not** through
  `engine.verified_allowlist`: that function refuses a disabled flow
  (`flow_disabled`, `engine.py:668`), which would turn "callee disabled"
  into drift of every ancestor (contradicting the rule above), and
  `flows.approval` importing `flows.engine` would be a cycle (the engine
  imports `approval`). Instead:
  - `approval.drifted(stored, *, workspace_id)` gains the keyword (the
    `subflow` entries name flow ids; the lookup is scoped
    `flow__workspace_id=workspace_id, flow__deleted_at=None`). Both
    existing callers already hold the version and pass
    `version.flow.workspace_id`: `engine.verified_allowlist`
    (`engine.py:675`) and preflight (`ops/preflight.py:4791`).
  - New helper `approval._callee_drifted(entry, *, workspace_id, depth)`,
    in `approval.py`, models imported inside the function (as
    `verified_allowlist` already does): it loads the callee flow's
    approved version and returns drift if there is none (retired, trashed,
    purged), if `definition_sha256(definition) != version.sha256`, if
    `"<sha256>:<allowlist_hash(stored)>"` differs from the entry's
    fingerprint, if `effect_allowlist(definition, workspace_id=…)` differs
    from the stored allowlist, or if `drifted(stored, workspace_id=…)` —
    one level deeper, at most 3 — is true. It **never looks at
    `flow.enabled`**: a disabled callee at any depth is not drift; its
    caller's step fails `subflow_unavailable` at run time.
  So a grandchild re-approved with a new definition, or a read tool whose
  spec changed under a callee, drifts every ancestor. Preflight
  `flows_subflows` runs the same helper. Tests: a read tool's spec change
  under a grandchild makes the root's start `allowlist_drift` and preflight
  FAIL naming the root and the grandchild; a **disabled** grandchild drifts
  nothing (root and child start, preflight WARN only) and the child's
  `subflow` step fails `subflow_unavailable`.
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
  (`trigger=subflow`, `depth`, `parent_run`). **It dispatches nothing**
  (D5 "Dispatch happens outside every context", below). The step row is recorded `succeeded` with
  output `{"run_id": <child>, "status": "running"}` and the engine raises
  `WaitingOnChild` (handled like `Paused`; a parent cancelled meanwhile →
  the child is cancelled and the parent ends `cancelled`, the
  `step_approval` withdraw pattern, `engine.py:605`–`:620`).
- **Dispatch happens outside every context.** The Celery publish guard
  (`proactive/apps.py:7`–`:19`, `before_task_publish` and `task_prerun` →
  `core.unattended.deny_task_if_unattended`, `unattended.py:150`) denies any
  task outside `PROACTIVE_UNATTENDED_TASKS` (`config/settings/base.py:1603`:
  only the two proactive tasks) with effect `celery_dispatch` while a
  context is open. `start_child` runs inside the parent's
  `flowrun:<parent>` context and a child's terminal write runs inside the
  child's (`engine.execute`, `:698`–`:709`), and an `on_commit` callback
  registered there fires while the context is still open (the step's or the
  terminal write's own `atomic()` commits inside it). So **no subflow code
  publishes a task from inside a run**, and `PROACTIVE_UNATTENDED_TASKS` is
  **not** widened. Instead:
  1. `start_child` only writes the child row (`queued`) and parks the
     parent (`waiting`) in one transaction.
  2. `flows.tasks.execute_run` and `resume_run` / `resume_parent`, after
     `engine.execute(...)` has returned (its `unattended_run` block is
     closed; the task itself runs with no context, `proactive/apps.py:15`–
     `:19` is a no-op there), call `subflows.dispatch_after(run)`: if the run
     is now `waiting` on a child that is `queued`, publish the child's
     `execute_run`; if the run is a child that is now terminal, publish
     `resume_parent(child_id)`.
  3. The tick (no context) is the backstop: `subflows.sweep()` publishes
     `execute_run` for `subflow` runs `queued` for more than 60 s and
     `resume_parent` for waiting parents whose child is terminal (D5
     "Return"). The existing reaper's `queued` cutoff (`2 ×
     FLOWS_RUN_TIMEOUT_S + 60`, `services.py:361`) is far beyond it, so a
     queued child is re-published long before it could be reaped.
     **Republish is capped:** before publishing, the sweep sets
     `subflow.republished_at` on the run with a conditional `UPDATE`
     (`republished_at` absent or older than 5 minutes; the row count is the
     claim), so a stuck child is re-published at most once per 5 minutes —
     about twice before the reaper takes it — and two overlapping sweeps
     publish once. The same marker (on the parent) caps `resume_parent`
     republishes. Test: three sweeps a minute apart over a stuck `queued`
     child → one publish; a fourth after 5 minutes → a second.
  `triggers.run_terminal` therefore gets **no** publishing hook; it only
  skips the trigger rows for a child (D5 "Error flows"). Owner web paths
  (`cancel_run`) and the tick have no context and may publish directly.
  Acceptance test (branch 1): a full tree — root `schedule` run → child with
  a read → return → `notify` — runs end to end with the publish guard
  **connected** (the default `ProactiveConfig.ready` signals, eager Celery
  so `task_prerun` checks every hop) and **zero** `celery_dispatch` denial
  rows; a companion test makes `start_child` try to publish from inside the
  context and asserts the denial, pinning why the design is as it is.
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
  every resume does today (ADR-019 decision 4, "per segment"). Because the
  executed counter is shared, a child's `step_count` (written from
  `engine.state.executed` by the terminal write, `engine.py:844`) is
  **cumulative** — the tree's executed steps up to the child's end, not the
  child's own; the audit's `executed_steps` likewise, while
  `recorded_steps` (`services.record_finished`) stays the child's own rows.
  The run page labels it ("ağaçta toplam"). `budget_out` carries the tree
  totals back. The child's terminal write stores `subflow.result` and
  `subflow.budget_out` **in the same `UPDATE`** as its terminal status (the
  `_execute_run` terminal update, `engine.py:836`–`:847`), so a terminal
  child always has them — except a child that ended through a path that
  never ran the engine (`_fail_before_start`, the reaper, `_dispatch`'s lost
  publish, a cancel): `resume_parent` then uses `budget_in` (or the
  parent's own state counters when that is missing too) and never fails on
  a missing `budget_out`.
  Gateway budgets (`flows.llm`, per workspace) are unchanged and shared by
  construction.
- **Input contract.** The child's `input` holds exactly the callee's
  declared `inputs`: a declared name the caller omits is present with
  `null` (templates see `input.<name>` as null, so `when` conditions such
  as `not_empty` work); an undeclared key is refused at approval
  (`subflow_input_mismatch`) and, should one reach run time (a callee
  re-approved with fewer inputs — which is drift anyway), is dropped, never
  passed through.
- **Output contract.** On success the child stores `subflow.result` = the
  scrubbed output of the callee's `output` step (`null` if `""` or the step
  was skipped). `output` may name any non-`approval` top-level step,
  **including a `read` step**: its connector data stays untrusted — derived
  for pinning in the caller, fenced in the caller's `llm` steps, plain text
  in `notify`, never in a notice — exactly as if the caller had read it
  itself; ≤ `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` (8 192): over it,
  `result = null, result_truncated = true` (not a failure). The parent's
  step output becomes `{"run_id", "status": "succeeded", "output",
  "output_truncated"}` — **untrusted, derived data** like any step output
  (`steps.<id>.output` is not a trusted root, so it can never fill a scope
  or destination field; fenced in an `llm` step; plain text in `notify`).
  The child's `notify` messages stay on the child run (the `flows.notified`
  probe covers it like any unattended run); they are not copied to the
  parent.
- **Resume claims refresh `started_at`.** Today the card-resume claim
  (`engine.py:776`–`:781`) sets `running` but leaves `started_at` at the
  first segment's start, and the reaper's `_stuck_filter` (`services.py:353`)
  reaps `running` runs whose `started_at` is older than `2 ×
  FLOWS_RUN_TIMEOUT_S + 60` (660 s by default): a run resumed after a long
  card wait — or, now, a long child wait — can be reaped `timeout` in the
  middle of a healthy segment (a pre-existing bug that subflows make
  common). Every resume claim (the card claim and the new `resume_parent`
  claim) also sets `started_at=now` in the same `UPDATE`; `started_at` thus
  means "current segment started", which is what the reaper and the
  per-segment deadline already assume. The run's first start stays
  readable from the `flow.run_requested` audit row and `created_at`. Test
  (branch 1): a run resumed 20 minutes after it parked (fake clock), still
  `running` 5 minutes into the resumed segment, is not reaped; one whose
  resumed segment is really stuck past the cutoff is.
- **Return.** `resume_parent(child_id)` is published by the child's task
  after the engine returned (or by the tick's sweep, above). The sweep,
  `redispatch_if_child_done(parent_id)`, handles a **missing** child (purged
  or never created) by publishing `resume_parent` with a "missing" marker so
  the parent ends `subflow_failed` rather than waiting forever; it runs
  from `services._resume_decided`, whose candidate list is **ordered by age**
  (`order_by("updated_at")` before the existing `[:50]` cap,
  `services.py:346`–`:348`), so a backlog never starves the oldest waits.
  `resume_parent` claims the parent with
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
  `subflow_error_code` is **carried up**, one level per return: when
  `resume_parent` fails a step `subflow_failed`, the step row's output gets
  `error_code` = the child's run `error_code` and `subflow_error_code` = the
  child's own carried value if the child itself failed `subflow_failed`,
  else the child's `error_code`. The root's step row therefore holds the
  deepest failure's code without any walk down the tree.
  After the claim the parent runs through `engine.execute(parent, resume=…)`,
  which re-verifies the parent's own version first (`verified_allowlist`),
  so two waits end differently than the bullets above:
  - **callee re-approved (changed definition) while its child waits on a
    card** — the child's version is now `retired`: when the card is decided
    the child's resume fails before start `not_approved`
    (`_fail_before_start`, `engine.py:714`); the card's own execution, if
    approved, is the approvals app's and is unchanged. Then the parent's
    resume fails before start `allowlist_drift` (its pin no longer
    resolves); the step row is updated first by `resume_parent`
    (`subflow_failed`, `subflow_error_code=not_approved`). Both runs end
    `failed`; the child fires nothing; the root's error flow fires **once**
    if the root's trigger is unattended (manual root: none). Test.
  - **parent flow disabled while waiting** — the child runs on (it is its
    own flow's run); the parent's resume fails before start
    `flow_disabled`, which is `failed` and, for an unattended root, fires
    its error flow (today's behaviour for a card wait too; documented, not
    changed).
- **Retries.** The `subflow` step is never retried (no `retry` key); the
  child's own `read`/`llm` steps retry under their own policies, counted in
  the shared `retry_slept`. A failed child is never re-run.
- **Error flows fire once, for the root.** `enqueue_for_terminal` returns
  early for a `subflow` run: a child enqueues **no** `flows.run_finished`
  rows and **no** error row (`subflow ∉ ERROR_SOURCE_TRIGGERS`). The failure
  propagates up as `subflow_failed`; only the root (if its trigger is
  unattended) fires its error flow. `failed_input` gains
  `"subflow_error_code"` (the deepest failed child's closed code, carried
  up one level per return — D5 "Return" — so `failed_input` reads it from
  the root's own failed step row with no walk down the tree; `""`
  otherwise) — still ids and closed codes only.
  The child's `flows.run_finished` **event** is still emitted (other
  subscribers, e.g. intents, see every run); only the flows trigger rows are
  skipped. A flow watching `flows.run_finished` of a callee therefore never
  fires on its subflow runs (documented; watch the root).
- **Unattended contexts.** A child always runs unattended from its approved
  version, whatever started the root (schedule, event, poll, webhook, error,
  or a manual run): the child never uses the web channel. A child started
  from a `poll` root receives poll items only through the parent's `input`
  mapping (derived).
- **Cancel and trash.** `cancel_run(parent)` cancels the **parent first**
  (so the resume the child's cancellation would cause can no longer claim
  it) and then its live child, recursively (depth ≤ 3), which withdraws the
  child's card.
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
  - `github_issues` → server `list_issues`. In current `github-mcp-server`
    releases this tool is **GraphQL-backed**: `state` is `OPEN` / `CLOSED`
    (uppercase, **no "all"**), ordering is `orderBy` (`CREATED_AT`, …) +
    `direction` (`ASC`/`DESC`), plus `labels`, `since`, `perPage`, `after`.
    Friday's serializer: `owner`, `repo`, `state` ∈ {`OPEN`, `CLOSED`}
    (default `OPEN`), optional `labels` (≤ 5 names, ≤ 50 characters, no
    control characters), `perPage` 1–20 (default 10); `orderBy=CREATED_AT`,
    `direction=DESC` **fixed by Friday** (not owner arguments). Any pull
    request a REST-shaped answer might include (`pull_request` key) is
    dropped by the reducer.
  - `github_pull_requests` → server `list_pull_requests`, **REST-backed**:
    `state` ∈ {`open`, `closed`, `all`} (default `open`), optional `base`
    (`BRANCH_RE`), `perPage` 1–20; `sort=created`, `direction=desc`
    **fixed by Friday**.
  - **Deterministic newest-first order is a hard requirement.** A tool is
    pollable (`poll_items` set) only if its pinned schema can express
    newest-created-first ordering and Friday always sends it: a test asserts
    the ordering properties exist in `SERVER_SCHEMAS[...]` and that every
    call the fake server records carries them. If the recorded live schema
    (owner pin check, below) cannot express it, that tool ships **without**
    `poll_items` (chat/flow read only) and is listed as not pollable.
  - Both `poll_items=PollItems(list_path="items", key="number",
    max_items=20, limit_arg="perPage", created_field="created_at")`;
    `FLOWS_POLL_SEEN_MAX` (1 000) ≥ 10 × 20 holds (`flows.E001`).
    `created_field` is a new optional `PollItems` field (default `""`, see
    "What fires" below); `spec_fingerprint(spec, poll=True)` adds it to the
    `poll_items` material **only when set**, so no Phase 20 approved poll
    version drifts (pinned).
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
  new version — `connectors/services.py:210`). **A `mismatch` is sticky until
  the manifest version changes** (`_sticky_disabled` returns the disabled
  statuses while `last_health.manifest_version == manifest.version`), so
  the follow-up commit that records the live schema **must bump the
  manifest to version 3**, or the tools stay disabled. The shapes above are
  this brief's best reconstruction (GraphQL `list_issues`, REST
  `list_pull_requests`); they may still differ in detail from v1.12.2, so
  **branch 3 most likely needs a second, reviewed commit after the owner's
  first pin check** (schema + reducer fixtures + version 3) — planned, not a
  failure. Compose `--tools=` and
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
  reduced object is `{"items": [...], "count": n}`; the reducer keeps the
  server's order (newest first, as requested). **It always fits:** the
  reducer guarantees the canonical JSON ≤ `CONNECTOR_RESULT_MAX_CHARS`
  (8 000) for 20 items by cutting titles to 60 and then dropping labels
  when needed — never dropping an item (a pinned test serialises 20
  maximal items), so a poll is never `poll_truncated`.
- **Item identity.** The poll key is the issue/PR `number`: unique and never
  reused within a repository, present in both REST and GraphQL result
  shapes, and the seen digest already binds the repository
  (`sha256(source_sha256 + key)`, `source_sha256` over `{tool, args}`).
- **What fires (the real semantics of a windowed list).** A poll sees only
  the newest `perPage` (≤ 20) items matching the arguments. An item fires
  when it **first becomes visible in that newest-N window** and its number
  is not in the seen set — "new to Friday", not strictly "newly created":
  - A seen number never fires again: an edited, commented, relabelled,
    closed or reopened item, a draft PR turned ready, or a force-pushed PR
    does not start a run.
  - **Window slide.** With an open-only state filter, closing a newer issue
    lets an older, never-seen open issue slide into the window. The
    `created_field` guard stops it: `flows.polling` marks an unseen item
    whose `created_at` is earlier than `baselined_at −
    FLOWS_POLL_CREATED_SKEW_S` (300 s, for clock skew between GitHub and
    Friday) as **seen without firing**. An unseen item whose
    `created_field` is **empty or unparseable** (the reducer emits `""` for
    a value failing its strict ISO-8601 regex) fails closed the same way:
    marked seen, not fired, and counted: `_finish` (`polling.py:392`) gains
    `skipped_undated` (an int, default 0) in the `flow.poll` audit
    metadata, and a non-zero count makes that poll write its audit row even
    when no run started and the outcome did not change (a count only, no
    item text). Polls of tools without `created_field` — every Phase 20
    source — are unchanged. No migration: `baselined_at` exists
    (`FlowPollState`, `models.py:280`).
  - **Overflow.** More than `perPage` new items between two polls: the
    oldest of them never enter the window and are never seen (documented;
    the owner picks `perPage` 20 and a short interval for a busy repo). An
    overflowed item that later slides back into the window (others closed)
    was created after the baseline and fires late — acceptable and
    documented.
  - With an open-only filter, an item opened and closed between two polls
    is never seen; `github_pull_requests` with `state: all` catches it; for
    issues the GraphQL tool has no "all".
  - An issue transferred into the repo gets a new number; its `created_at`
    is the original one, so the skew guard suppresses it when it is older
    than the baseline (documented).
  "Updated items" triggers stay deferred (they need a per-trigger key choice
  in `PollItems`, a reviewed extension).
- **Rate limits (honest version).** Friday cannot see GitHub's status code,
  `Retry-After` or `X-RateLimit-Remaining`: the server makes the HTTP call
  and returns an `isError` tool result whose text is all Friday gets. So:
  - new optional `ToolPolicy.classify_error: Callable[[CallResult], str]`
    (reads only; its answer must be in `{"rate_limited", "tool_error"}`,
    anything else is `tool_error`). GitHub's matches a closed, case-
    insensitive pattern list on the error text in memory (`rate limit
    exceeded`, `secondary rate limit`, `abuse detection mechanism`) →
    `rate_limited`; no bare `429` pattern (it would match an issue number or
    any other digits in an error text). The text
    is never stored, logged or returned. A misclassification fails safe
    either way (a failure count or a longer wait).
  - `flows.polling._read` keeps `rate_limited` distinct: new outcome
    **`poll_rate_limited`**, in a new `DEFERRED_OUTCOMES` set — **not** a
    failure outcome: it does not increment `failures` and so never feeds the
    `FLOWS_POLL_FAILURE_BACKOFF` doubling (a provider asking us to wait is
    not a broken source), nor does it reset `failures`. `run_due_polls`
    (`polling.py:179`, which already reads the state per due flow) also
    reads `last_outcome` and `last_polled_at`: when the last outcome is
    `poll_rate_limited`, let `until = last_polled_at +
    FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` (60; GitHub's primary window is
    one hour). **If `until > now`**, the claim defers: it sets
    `next_run_at = until` and dispatches nothing. **Otherwise** (a stale
    `poll_rate_limited`) the claim proceeds exactly as today —
    `next_run_at = next_poll(...)` and the poll is dispatched. A
    rate-limited flow is thus re-claimed once, at `until`, never every
    tick, and never waits twice. The claim stays the only writer of
    `next_run_at` besides `sync_trigger` (the structural writer test is
    unchanged). This applies to every pollable read whose connector reports
    `rate_limited` (the HTTP bridges' 429 included) — a small, safer change
    for Phase 20's sources too; preflight `flows_polls` WARNs on it.
  - `extract_items`: a result with **no reduced structure that was not
    truncated** now ends `poll_shape` instead of `poll_truncated`
    (`polling.py:305`–`:306`). This changes Phase 20 sources too (a bridge
    that returned no structure was reported as truncated, misleading the
    owner into lowering `limit`); the Phase 20 test that pins the old code
    (`flows/tests/test_poll_triggers.py:335`) is updated in branch 3, and
    the runbook's outcome list says so.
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
  `FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` (60), `FLOWS_POLL_CREATED_SKEW_S`
  (300). No secret, no new key, no new env var for GitHub.
- **No new LLM purpose, prompt or budget.** A child's `llm` steps use
  `flows.llm`, each call its own `ModelUsage` row (CLAUDE.md rule 3).
- New audit actions: `flow.subflow_started`; changed: `flow.run_requested`
  (`parent_run`), `flow.run_finished` (`parent_run`). `connector.read`
  unchanged (the two new tools appear with their names; `outcome`
  `rate_limited` is new for GitHub).
- Migrations: **one, in branch 1 only** (`flows`): `FlowRun.parent_run`,
  `FlowRun.subflow`; `TriggerKind` gains `subflow` (choices only).
  Reversible, data-free. Branch 3 adds **no** migration (the `created_at`
  guard uses the existing `FlowPollState.baselined_at`; `PollItems` and
  manifests are code), so the two parallel branches never race on a
  migration number. `connectors`: none.

### D10 — Preflight rows and the owner probe
- `flows_subflows` (branch 1): per approved caller — every `subflow` entry's
  pin still resolves **and, recursively, each callee's own
  `verified_allowlist` passes** (D4 "Drift is transitive"; else **FAIL**:
  "re-approve <id prefix>; a callee or a callee's tool changed", naming the
  deepest drifted flow — the run would refuse `allowlist_drift`); a caller
  whose call tree would now be refused `loop_shape` → FAIL; callee disabled →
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
  hold). (6) Subflows **would** have added a loop shape — a caller watching
  expired cards calling a callee that makes cards — which is closed by
  `loop_shape` following the call graph and `self_card` following the
  `parent_run` chain (D3); a child itself enqueues no trigger rows. The
  Phase 20 cross-flow card-sweep loop between two **independent** flows
  (ADR-024 residual risk) is unchanged, and a callee with an `approval` step
  can now sit on either side of it (still bounded by the same per-flow
  hourly/daily caps and the card TTL). (7) Overflow: more than `perPage` new
  GitHub items between two polls are partly never seen (D7 "What fires").

## Branches (each reviewed by an independent Sonnet reviewer, APPROVE before merge into `integ/phase-13`)

**Order and parallelism.** Branches 1 and 3 touch disjoint code (1:
`backend/flows/` except `polling.py`, the only migration; 3:
`backend/connectors/`, `backend/tools/registry.py` (`PollItems.
created_field`), `flows/polling.py`, `flows/approval.py`'s
`spec_fingerprint` poll material only, `deploy/docker/compose.yml`,
`docs/mcp/`) and can be built **in parallel** in separate worktrees, each
with its own `DJANGO_TEST_DATABASE_NAME`. Their shared files, each touched
in separate sections: `config/settings/base.py`, `.env.example`,
`ops/preflight.py` and `docs/adr/ADR-025-subflows-and-github-polls.md`
(each adds its own "As landed" notes) — plus `flows/approval.py`, where
branch 1 edits `effect_allowlist`/`drifted` and branch 3 only the `poll`
branch of `spec_fingerprint`. Branch 3's `spec_fingerprint` /
`created_field` tests live in **their own file**,
`flows/tests/test_poll_created_field.py`, not in `test_approval.py` (which
branch 1 edits), so the two branches never conflict in a test file.
Whichever merges second rebases (no semantic overlap).
Branch 2 is frontend-only and starts after branch 1's API is merged (it may
be drafted against the API contract in D6 with mocked fetches, but merges
after 1). Branch 4 is last.

### 1. `feat/p21-subflow-steps` — D2–D6 backend, D8, preflight `flows_subflows`
Scope: `subflow` trigger in `schedule.trigger_problems` and step in
`schema` (keys, top-level rule, literal `flow`, step cap); new
`flows/subflows.py` (`subflow_problems`, `call_graph`, `tree_uses_kind`,
`start_child`, `dispatch_after`, `sweep`, `redispatch_if_child_done`,
resume helper); `FlowRun.parent_run` / `subflow` + **the phase's only
migration**; `TriggerKind.SUBFLOW`; `engine.step_subflow`,
`WaitingOnChild`, child budget initialisation, `result`/`budget_out` in the
terminal `UPDATE`, `_execute_run` resume branch keyed by
`subflow_step`/`child_run`; the `enqueue_for_terminal` early return for
child runs (no publishing hook in `run_terminal`); `loop_shape` over the
call graph and `_is_self_card` over the `parent_run` chain;
`failed_input.subflow_error_code` (carried up); `services` (cancel cascade
parent-first, `start_unattended_run` refuses `subflow`, `_resume_decided`
ordered by age, the graph advisory lock in `create_version` /
`approve_version`); `tasks.resume_parent` and `dispatch_after` in
`execute_run` / `resume_run` / `resume_parent`, `subflows.sweep` in the
tick; `approval.effect_allowlist(…, workspace_id=)`, transitive `drifted`
over `subflow` entries; `preview_version.subflows`; the D6 API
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
  `sha256:allowlist_hash`; approving a callee version with a **changed
  definition** makes the caller's next start `allowlist_drift` (an
  identical re-approval does not — pinned); a read-tool spec change under a
  grandchild drifts the root (transitive); disabling the callee makes the
  step fail `subflow_unavailable` without drift; **a disabled grandchild
  drifts nothing** — the root and the child start, `flows_subflows` does
  not FAIL, and the child's step fails `subflow_unavailable`; the review
  hash changes when the callee is approved with a changed definition or
  allowlist between review and approve (`conflict`).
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
- Publish guard: the full tree runs with `proactive`'s publish/prerun guard
  connected and zero `celery_dispatch` denials; a publish from inside the
  context is denied (pinned); a `queued` child whose publish was lost is
  published by the tick's sweep; a terminal child whose `resume_parent`
  publish was lost is resumed by the sweep.
- Wait-path holes: a waiting parent whose child row is gone ends
  `subflow_failed` via the sweep; with 60 waiting runs the sweep handles the
  oldest 50 first; a child reaped `timeout` (no `budget_out`) resumes its
  parent without error; cancel order (parent first) leaves no resumed
  parent; a callee re-approved with a changed definition while its child
  waits on a card → child `failed`/`not_approved`, parent
  `failed`/`allowlist_drift` with the step row `subflow_failed`/
  `subflow_error_code=not_approved`, exactly one root error row for an
  unattended root and none for a manual root; a parent disabled while
  waiting ends `failed`/`flow_disabled` and its child still completes.
- Loop shape and `self_card` through callees (D3), and the concurrent
  approval race (D3) on real Postgres.
- Input/output: an omitted declared input is `null` in the child; an
  `output` pointing at a `read` step returns its data to the parent as
  derived data (an `approval` step in the parent cannot use it in a
  destination field: `unpinned_destination`).
- `flows_subflows` rows: PASS/WARN/FAIL fixtures for each case above,
  including transitive drift and a now-refused loop shape.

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
two tools with recorded fixtures; `tools.registry.PollItems.created_field`
(+ its `spec_fingerprint` material only when set); `flows/polling.py`
(`rate_limited` → `poll_rate_limited` in `DEFERRED_OUTCOMES`; the claim's
`until > now` deferral; the `created_field` skew guard; `extract_items`: no
structure and not truncated → `poll_shape`, with the Phase 20 test at
`flows/tests/test_poll_triggers.py:335` updated); settings; preflight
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
- Ordering: `SERVER_SCHEMAS` for both tools contain the ordering
  properties, and every call the fake records carries `orderBy=CREATED_AT,
  direction=DESC` (issues) / `sort=created, direction=desc` (PRs); the
  ordering test, run over a schema fixture without those properties,
  fails (so a pin update that loses them cannot keep `poll_items`).
- Poll: baseline → no run; one new issue number → one run with only that
  item; an edited/relabelled/closed issue (same number, new `updated_at`)
  → no run; a new PR on `github_pull_requests` → one run; an unregistered
  repo → `read_refused` before any server call (the fake records none).
- **Window slide:** baseline sees issues 30..11 (perPage 20, open); issue
  30 is closed and issue 10 (created before the baseline) slides into the
  window → no run, 10 is marked seen; issue 31 (created after) → one run
  with 31 only. **Overflow:** 25 new issues between two polls → one run
  with the newest 20 (in `FLOWS_POLL_MAX_ITEMS`), the other 5 never fire
  (pinned as the documented behaviour). **Undated:** a new issue whose
  `created_at` is missing or malformed → no run, marked seen (it never
  fires later either), `skipped_undated: 1` in that poll's `flow.poll` audit row. Phase 20 sources (no
  `created_field`) keep their old behaviour (pinned).
- Rate limits: an `isError` result with GitHub's rate-limit text →
  `ReadToolError("rate_limited")` → poll outcome `poll_rate_limited`
  (`failures` unchanged) → the next claim before 60 min dispatches nothing
  and sets `next_run_at = last_polled_at + 60 min`; a stale
  `poll_rate_limited` (last poll 2 h ago) polls on the next claim and is
  not re-claimed every tick; an error text that merely contains `429`
  (e.g. "issue #429 not found") is `tool_error`; any other error text →
  `tool_error`; a flow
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
   `github_issues` or `github_pull_requests` is `mismatch` (expected, D7),
   hand the live `tools/list` schema to a reviewed commit that records it
   and bumps the manifest to version 3 (Phase 5 "Pin provenance") — until
   then the tools stay disabled (fail closed).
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
`connectors_github_polls` PASS in `make preflight`. **Expected follow-up:**
the reconstructed `list_issues` / `list_pull_requests` schemas will very
likely differ from the live v1.12.2 server, so after the owner's first pin
check branch 3 is followed by a second reviewed commit that records the
live schemas, adjusts the serializers/reducer fixtures and bumps
`MANIFEST.version` to **3** (a `mismatch` is sticky per manifest version);
GitHub polls count toward this go/no-go only from that commit on. The PAT
change, the pin check and the probe remain the owner's steps.

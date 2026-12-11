# Phase 20 — Flows and channels v2.1: finishing the deferred automation pieces (brief)

Status: written 2026-12-11 after Phase 19 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §G: Phases 14–19 are implemented
server-side; everything left in the 3.0 plan is owner/Mac hardware work).
The owner asked to keep developing autonomously. This phase is built only
from items that the Phase 14, 15 and 16 briefs **explicitly deferred** and
that need no owner hardware, account or money: step retries, internal-event
triggers, the error flow (with the notices bridge it needs to be useful),
app-event polling triggers, email `channel_send` and IMAP IDLE. Each was
re-checked against the code below; nothing listed here exists yet.
Integration branch: `integ/phase-13`. Not started; every branch below is
reviewed by an independent Sonnet reviewer (APPROVE) before it merges.
Everything stays on this Mac: no new sidecar, no new published port, no new
listener, no new Python dependency. ADR-024 (Proposed) is written with this
brief and lands with this docs change (`docs/p20-brief`); each implementing
branch adds an "As landed" note to the decision it implements. Revised
2026-12-11 after an independent review (REVISE: 3 major, 8 minor; every
finding re-checked against the code).

Status (2026-12-11): **Complete.** All seven branches are merged (or, for
the closeout, proposed for merge) on `integ/phase-13` after independent
review: 1 `feat/p20-step-retries` (merge `ff354c89`: `retry` on `read`/`llm`
steps, the kept `read_unavailable` code, one row per attempt), 5
`feat/p20-email-send` (`d0b9cd8a`: email `channel_send`, the subject, the
per-account cap under the account lock), 2 `feat/p20-event-triggers`
(`a79da318`: the `event` trigger, `sync_trigger`, the emit-context hook,
`FlowTriggerQueue`, depth, the drain, `flows_triggers`), 6
`feat/p20-imap-idle` (`2b91604f`: `session_mode`, `run_session` over
`imaplib`'s documented API, the fallbacks, the `idle` setting,
`channels_email_idle`), 3 `feat/p20-error-flows` (`7a22da39`: the `error`
trigger, `Flow.error_flow`, the `flows.notified` notices bridge,
`flows_error_flows`), 4 `feat/p20-poll-triggers` (`adb52877`: `poll_items`
opt-ins, the `poll` trigger, `FlowPollState`, the `flowpoll:` context, the
reset endpoint, `flows_polls`) and 7 `chore/p20-closeout` (the e2e
`ops/tests/test_flows_channels_v21_e2e.py`; the branch-4 review minors --
seen-set recency, only `55P03` is `poll_busy`, one query for the list's
poll states, `poll_failure` for a flow that never baselined; runbook
`docs/runbooks/flows-channels-v2-1.md`; the "Known limits" of
`docs/runbooks/flows.md` and `docs/runbooks/channels.md`). Deferred:
unchanged (see Deferred below). The two-week go/no-go, enabling the
heartbeat, pairing an email contact and every live server check remain the
owner's steps.

**Implementation policy (this phase, as Phase 19).** Implementing agents make
**no real network call** — no real IMAP, SMTP or HTTP server, no owner key,
no owner mailbox. Every adapter and connector is exercised against the
existing fakes (`channels/tests/email_fakes.py`, the connector fake servers,
`httpx.MockTransport`) and the autouse non-loopback `connect` guard in
`backend/conftest.py` (Phase 19 branch 1a) stays on. IMAP IDLE responses are
hand-written fixtures from RFC 2177 / RFC 9051 (each fixture's header cites
the RFC section). Live confirmation against a real mail server is an owner
step recorded in the runbook.

## Goal
Close the automation gaps n8n users notice first, inside Friday's rules: a
flaky read retries a bounded number of times instead of failing the whole
run; a flow can start when something happens inside Friday (a task
completed, a card decided, another flow finished) or when a connector shows
something new (a feed item, a Todoist task, a calendar event, a mail
matching a search); a failed unattended run can start the owner's chosen
error flow and the owner hears about a flow's messages through the existing
heartbeat notices; Friday can start an email to a paired contact through
the same gated `channel_send` card as every other channel; inbound mail
arrives in seconds through IMAP IDLE instead of every two minutes. **Nothing
widens a rule:** no write is ever retried; every trigger starts only an
approved version inside its computed allowlist (ADR-019); every unattended
read is an allowlisted `(read_tool, name)` pair (ADR-016's deny guard);
every outbound message Friday starts is a card decided on the web (ADR-004,
ADR-020); chains of flows are depth-bounded.

## Baseline (verified against the code)

### Flows (Phase 14, ADR-019)
- **Schema.** `flows/schema.py:19` `TRIGGER_KINDS = {"manual", "schedule",
  "webhook"}`; `:20` `STEP_KINDS = {"read", "transform", "foreach", "notify",
  "llm", "approval"}`; `:30`–`:37` `_STEP_KEYS` (strict: an unknown key is
  `unknown_keys`, `:97`). No step carries a retry policy. Trigger validation
  is `flows/schedule.py:35` `trigger_problems` (manual/webhook take no other
  key; schedule is `every_minutes` 5–1440 or `at` + `weekdays`).
  `read_tools_used` (`schema.py:252`) walks steps only — a trigger names no
  tool today.
- **Models.** `flows/models.py:127`–`:134` `FlowRun.TriggerKind` already
  has `EVENT = "event"`, but **nothing produces it** (**Surprise:** a dead
  enum value since branch 1; `grep -rn TriggerKind.EVENT backend` finds no
  user). `:136` `ATTENDED_TRIGGERS = {MANUAL}`; `trigger_kind` is
  `max_length=10` (`:140`). `FlowStepRun.attempt` exists (`:181`, default 1)
  but **is never set above 1** (**Surprise:** the column was reserved for
  retries in branch 1). `Flow.next_run_at` (`:28`) is the schedule cursor,
  indexed with `enabled` (`:44`).
- **Engine.** `flows/engine.py:326` `step_read` maps **every**
  `registry.ReadToolError` to `read_refused` (`:348`–`:349`) and any other
  exception to `read_failed` (`:352`–`:353`). **Surprise:** the read's own
  closed code (`timeout`, `transport_error`, `rate_limited`,
  `proxy_unavailable` — `connectors.mcp_client.ConnectorError` codes,
  re-raised as `ReadToolError(exc.code)` at `connectors/reads.py:240`–`:243`)
  is lost, so a transient failure cannot be told from a refusal today.
  `step_llm` (`:380`) maps `BudgetExceeded` → `budget_exceeded` and
  `GatewayError` → `llm_unavailable` (`:412`–`:415`); the gateway itself
  already falls back along chains and rotates key pools (Phase 19).
  `step_approval` (`:419`) creates the card and pauses; resume is by
  top-level index (`:462`, `:646`). `_check_budget` (`:224`) checks wall
  time, executed steps and cancel **between** steps. `_execute` sets
  `request_id_var = "flowrun:<id>"` (`:624`) but **resets it in `finally`
  (`:662`) before the terminal write and its `emit_run_finished`
  (`:669`–`:685`)** (**Surprise**, relevant to D3: an event handler cannot
  learn the source run from the request id). Unattended runs execute inside
  `unattended_run(f"flowrun:{run.pk}", allowed_effects=…)` (`:543`–`:554`),
  which **is** still open at that emit.
- **Services.** `flows/services.py:401` `start_unattended_run` refuses
  attended triggers, needs an approved version whose trigger kind equals the
  run's (`:417`), enforces `FLOWS_RUNS_PER_DAY` under a workspace row lock,
  and **starts with `deny_if_unattended("flow_run_start")` (`:407`)**: no
  flow run (or any unattended context) can start another run directly.
  `run_due_schedules` (`:551`) claims rows by advancing `next_run_at` first
  and never catches up; it runs from `flows.tasks.tick` (`tasks.py:46`,
  beat every minute, `config/celery.py:296`). `approve_version` (`:209`)
  stores the computed allowlist and sets `next_run_at` from the trigger
  (`:247`–`:249`). Terminal writes emit `flows.run_finished` at
  `engine.py:572`, `engine.py:685`, `services.py:324`, `:462`, `:476`
  (through `_emit_finished`, `:494`).
- **Allowlist.** `flows/approval.py:65` `effect_allowlist` (one
  `read_tool` entry per step tool with `spec_fingerprint` `:26`, which adds
  `flow_context` to the material **only when set** `:48`–`:50` — the
  backward-compatible pattern this phase reuses); `:111`
  `pinning_problems` (every argument of a read whose spec has
  `scope_fields=None` must be literal); `:136` `unavailable_tools` (a read
  not opted into `flow` is `not_unattended`); `:150` `allowlist_effects`
  derives `("connector_read", name)` from each `read_tool` entry; `:164`
  `drifted`.
- **Events.** `core/events.py` (Phase 18 D5): `emit` dispatches on commit;
  each handler runs in its own `atomic()` under `statement_timeout`, and
  `dispatch` catches **`Exception` only** (`:373`) — **Surprise:**
  `core.unattended.UnattendedDenied` is a `BaseException`, so a handler that
  touched a guarded service inside a flow run's context would propagate into
  the emitter. The contract (ADR-022 decision 4) allows "bookkeeping writes
  only, through one indexed `queryset.update()`". Registered kinds:
  `tasks.completed`, `approvals.decided`, `flows.run_finished`,
  `harness.implementation_finished`, `nodes.came_online`; the only
  subscriber is `intents/handlers.py:111`. `flows/event_kinds.py:12`–`:13`
  records "flow event triggers … stay deferred (ADR-019's event-depth rules
  are not written yet)".
- **Notices.** `notify` steps write only `FlowRun.messages`; the flows
  runbook lists "the notices bridge" as not built
  (`docs/runbooks/flows.md:117`–`:118`, Phase 14 brief branch 3). The bridge
  pattern exists: `intents/probes.py` (a `core.probes` notice probe the
  owner-enabled heartbeat turns into one notice per new key);
  `core/probes.py:40` `DIGEST_SECTIONS` and `:58` `LINK_PATTERNS` have no
  `flows` entry.
- **Imports.** `pyproject.toml:932` "only assistant, hud, ops may import
  flows"; `:938` flows may import only core, workspaces, accounts, audit,
  tools, ai_core, approvals (models, services) and the memory scrubber.

### Connectors (Phase 15)
- `connectors/manifest.py:147` `ToolPolicy.flow_read`; `:303`–`:311` only a
  sync read may opt in, never manifest-wide. Flow-readable today:
  `feeds.feed_items` (`manifests/feeds.py:56`), `hn_front_page`/`hn_search`
  (`hacker_news.py:92`, `:105`), `todoist_tasks`/`todoist_projects`
  (`todoist.py:180`, `:190`), `mail_search`/`calendar_agenda`
  (`google.py:258`, `:281`), the GitHub reads (`github.py:284`, e.g.
  `github_ci_status`), Notion (`notion.py:264`, `:278`), weather,
  Wikipedia, Home Assistant `ha_states`, the web tools. **Surprise:** there
  is **no GitHub issue-list read** (the reads are PR status, CI runs and
  branch head), so "new GitHub issue" cannot be a poll source without a new
  pinned MCP tool — out of scope.
- `connectors/reads.py:176` `perform_read` returns the reduced structure
  (`ReadResult.structured`) **only over the `flow` channel and only when the
  result was not truncated** (`:282`); it calls
  `deny_if_unattended("connector_read", subject=policy.name)` first (`:194`).
- `tools/registry.py:561` `run_read_tool` is the only sanctioned read call
  site: inside a context the `flow` channel needs `("read_tool", name)` in
  `allowed_effects`. `ReadToolSpec` (`:383`) has no notion of "items" or an
  item key.
- Phase 15 D6 deferral: "App-event triggers (`{"kind": "poll"}` over a flow
  read with a delta baseline)".

### Channels (Phase 16, ADR-020)
- `channels/send.py:94` `UNSUPPORTED_KINDS = {CHANNEL_EMAIL}`: the request
  (`:151`–`:152`) and the execution refuse email with `unsupported_kind`;
  `_sendable_peers` (`:503`–`:508`) hides email peers from the router's
  draft vocabulary; `DESCRIPTION` (`:97`) names only Telegram, Discord,
  Slack, Signal. `run` (`:399`) starts with
  `deny_if_unattended("external_send", subject=TOOL_NAME)` and sends once,
  never retried. `build_spec` (`:623`) declares
  `destination_fields={"peer"}`. `SendArgs` (`:107`) is `peer` + `text`
  (1–4 000). Per-peer cap `CHANNEL_SEND_PER_PEER_PER_DAY`
  (`config/settings/base.py:1743`, 20).
- `channels/adapters/mail.py:573`–`:576` `EmailAdapter.send` raises
  `SendFailed("reply_only")`; `send_reply` (`:578`) builds a reply
  (`Auto-Submitted: auto-replied`, `In-Reply-To`) and `_deliver` (`:602`)
  speaks SMTP over implicit TLS or mandatory STARTTLS to the pinned,
  host-guarded address. Email replies are capped separately
  (`channels/pipeline.py:78` `EMAIL_REPLIES_PER_PEER_PER_DAY = 20`).
- `mail.py:9`–`:12` and ADR-020 decision 6 (`ADR-020…:126`–`:129`): "no IDLE,
  which Python 3.12's `imaplib` lacks"; `POLL_INTERVAL_SECONDS = 120`
  (`:82`); `poll_once` (`:366`) opens a connection per poll and `_poll`
  (`:398`) logs in, selects read-only and fetches past the
  `(UIDVALIDITY, last UID)` cursor. The backend is pinned to Python 3.12
  (`backend/pyproject.toml:5`, `deploy/docker/Dockerfile.dev:2`).
  `imaplib.IMAP4` documents `send(data)`, `readline()` and `socket()` as
  public methods, so IDLE (RFC 2177) can be spoken without private API and
  without a new dependency.
- `channels/runner.py:117` `pollable(kind)` / `:129` `streaming(kind)`
  choose the mode **per kind**, from class attributes (**Surprise:** an
  account cannot be "streaming when the server offers IDLE, else polled"
  today). Streaming sessions (`:308` `_run_session`) hold the account's
  advisory lock for the connection's life on their own DB connection and
  stamp `last_ok_at` at most once a minute; backoff `:76`–`:77`.

### Preflight
`ops/preflight.py:4847` `check_flows` (rows `flows_ai`, `flows_beat`,
`flows_credential_key`, `flows_schedules`, `flows_allowlists`,
`flows_recent_runs`); `:5157` `check_channels` (`channels_accounts`,
`channels_poll`, `channels_pairing`, `channels_email_auth`).

## Decisions

### D1 — Where each piece lives (one-way imports)
| Piece | Lives in | Reached by |
|---|---|---|
| Step retry policy, schema, engine loop | `flows` (`schema`, `engine`) | — |
| Event/error trigger queue, subscriber, depth, drain | `flows` (new `flows.triggers`, models `FlowTriggerQueue`) | `core.events` (subscription only), the `flows.tasks.tick` beat |
| Poll triggers (state, task) | `flows` (new `flows.polling`, model `FlowPollState`) | the tick |
| Item-key declaration of a poll source | `tools.registry.ReadToolSpec.poll_items` + `connectors.manifest.ToolPolicy.poll_items` | `flows.polling` (through the registry only) |
| Notices bridge | `flows.probes` (a `core.probes` spec) | the heartbeat (`proactive`, through `core.probes` only) |
| Email `channel_send` | `channels.send` + `channels.adapters.mail` | `tools.registry` (existing registration) |
| IMAP IDLE | `channels.adapters.mail` + `channels.runner` (per-account mode hook) | `manage.py run_channels` |

No new app and no new import edge: `flows` keeps its contract
(`pyproject.toml:938`; it already imports `core` and `tools`), and still
imports neither `connectors` nor `channels` — a poll read goes through
`tools.registry.run_read_tool`, the item key through the registry spec.
`connectors` already imports `tools`. `channels` gains nothing new. Each
branch's reviewer runs `uv run ruff check . && uv run lint-imports`.

### D2 — Step retries (bounded, reads and model calls only)
- **Schema.** An optional step key `retry: {"attempts": 2..3,
  "backoff_seconds": 1..30}` is allowed **only** on `read` and `llm` steps;
  `attempts` is the **total** number of tries including the first (2 = one
  retry, 3 = two retries);
  on any other kind (`approval`, `notify`, `transform`, `foreach`) it is
  refused at validation (`retry_not_allowed`). Unknown keys inside `retry`
  are `unknown_keys`. Being part of the definition, it is covered by the
  version's sha256 and therefore approved with the version; the allowlist
  and its hash do not change (no new effect).
- **What is retried (closed sets).** A `read` step is retried only when the
  read raised a `ReadToolError` whose code is in
  `RETRYABLE_READ_CODES = {"timeout", "transport_error",
  "proxy_unavailable"}`; the engine now keeps the code: those end as the new
  run code `read_unavailable`, every other `ReadToolError` stays
  `read_refused`, an unexpected exception stays `read_failed` (not retried:
  a deterministic bug must not run three times). An `llm` step is retried
  only when the gateway call itself raised `GatewayError` (after the
  gateway's own chain and pool fallback). `step_llm` also raises
  `llm_unavailable` when the `friday_flows_llm` prompt is missing
  (`engine.py:389`-`:390`): that is deterministic and is **not** retried.
  The engine marks the retryable case explicitly
  (`StepFailed(code, retryable=True)`, raised only from the `except
  GatewayError` branch and the transient-`ReadToolError` branch) and the
  retry loop retries only `retryable` failures; the stored code stays
  `llm_unavailable` / `read_unavailable`. **Never retried:** `read_refused`, `read_failed`,
  `rate_limited` (the provider asked us to stop; the next trigger tries
  again), `budget_exceeded`, `unattended_denied`, `template_error`,
  `limit_exceeded`, `timeout` of the run, every `card_*` code — and never
  an `approval` step, a card's execution or a `channel_send` delivery (a
  write is decided once by the owner and executed at most once; ADR-004,
  ADR-020 decision 4 unchanged). A structural test pins that `retry` is
  reachable only from `step_read` and `step_llm`, and a runtime test makes
  the reads around an `approval` step fail transiently and asserts the
  approval step ran once and `create_request` was called once.
- **Backoff.** Attempt *n* (n ≥ 2) waits `backoff_seconds × 2^(n−2)` with
  ±20 % jitter, capped at `FLOWS_RETRY_MAX_DELAY_S` (30). The total retry
  sleep of a run is capped at `FLOWS_RETRY_MAX_TOTAL_S` (60) and by the
  run's remaining wall time: a retry that would end past the deadline is
  not attempted (the step fails with its last code). The engine sleeps in
  the task (`time.sleep` behind an injectable clock for tests) in slices of
  ≤ 5 s and runs `_check_budget` (cancel, timeout) before each attempt.
  Rationale for in-task sleep: a run is one Celery task with in-memory
  context and foreach positions; persisting a mid-foreach resume point (as
  the approval pause does only at top level) is not small, and the caps
  keep a worker busy ≤ 60 s.
- **Accounting.** Every attempt counts as an executed step
  (`FLOWS_MAX_EXECUTED_STEPS`) and gets its own `FlowStepRun` row
  (`attempt` = 1, 2, 3; failed attempts `failed` with their code, the last
  one succeeded or failed); `step_count` counts all. Each `llm` attempt is
  its own gateway call and therefore its own `ModelUsage` row(s) under the
  `flows.llm` budget (CLAUDE.md rule 3; Phase 19 reservations hold across
  them). Each connector attempt writes its own `connector.read` audit row
  with the run's request id. `flow.run_finished` gains `retries` (count, no
  content).
- **Inside foreach.** Allowed (a read inside a loop may retry), bounded by
  the same caps; the retry sleep cap is per run, not per iteration.

### D3 — Internal-event triggers (with depth)
- **Schema.** `{"kind": "event", "event": "<registered kind>", "subject":
  "<opaque id>" | "", "condition": "" | "<attr>=<value>"}`. Validated at
  `create_version` and again at `approve_version` (owner, web, so an actor
  exists): the kind is registered (`core.events.get_kind`), the condition is
  one of the kind's closed conditions (`is_condition_allowed`), a non-empty
  subject passes `core.events.validate_subject(kind, workspace, actor,
  subject)` (for `flows.run_finished`: a live flow of this workspace, **not
  the flow itself** — `self_trigger`). Codes: `unknown_event`,
  `bad_condition`, `subject_invalid`, `self_trigger`, `loop_shape`. The
  kind/subject/condition are part of the definition, hence the sha256.
- **Who emits each kind (verified; drives the loop rules below).**

  | Kind | Emit sites | Driven by |
  |---|---|---|
  | `tasks.completed` | `tasks/services.py:297` `complete_task`, reached only from `tasks/views.py:31` | a person (web) |
  | `approvals.decided` approved / rejected | `approvals/services.py:529` `approve_request`, `:558` `reject_request` (web-only decisions) | the owner |
  | `approvals.decided` expired (revoke or expiry) | `approvals/services.py:232` `revoke_request` -- by the owner from `harness/services.py:765` and `flows/services.py:486` (`cancel_run`, web, no context), by the **system** from `harness/drivers/approval_mapping.py:213` (`actor=None`) and `flows/engine.py:472` (`actor=None`, while the run executes); `approvals/services.py:180` `_expire_if_stale` (decision-time backstop); `approvals/tasks.py:58` `_expire_one` (the **beat sweep**: no person, no context) | mixed -- **system** for the sweep, the backstop and the `actor=None` revokes |
  | `harness.implementation_finished` | the terminal writes in `harness.services` / `harness.implementation_execution` (worker transitions) | system |
  | `nodes.came_online` | `nodes/presence.py:51` (`record_hello`) | system (a device) |
  | `flows.run_finished` | the five flows terminal sites (Baseline) | in-process (below) |

  So "the owner is the brake" holds only for owner-driven emits. Rules:
  (a) **`loop_shape`** (refused at `create_version` and at approval): a
  flow that has an `approval` step may watch `approvals.decided` only with
  `decision=approved` or `decision=rejected` -- never unconditioned and
  never `decision=expired` (its own card expiring in the beat sweep would
  re-enter it with no person involved). (b) **Self-card detector** (at
  drain, not in the handler; defence in depth behind (a)): an
  `approvals.decided` row with `decision=expired` whose subject is a card
  created by a run of the same flow is dropped `self_card` and audited. To
  make this an indexed lookup rather than a JSON filter on
  `FlowStepRun.output`, `FlowStepRun` gains `request_id` (nullable UUID,
  `db_index=True`), written by `step_approval` together with its output; the
  detector is `FlowStepRun.objects.filter(request_id=subject,
  run__flow_id=row.flow_id).exists()` (not `FlowRun.waiting_request_id`,
  which the resume clears and may already be `None` when the expiry is
  drained). An owner's approve/reject of
  the flow's own card is not dropped: the owner is the brake there.
  (c) **Daily cap for system roots:** besides the hourly cap, `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` (50)
  bounds event runs per flow per day (`daily_cap`), so a flapping node or a
  harness storm cannot spend the workspace's whole `FLOWS_RUNS_PER_DAY`.
  Every drop is audited `flow.trigger_dropped` with its reason.
- **Denormalised match columns, one writer.** `Flow.trigger_kind`,
  `trigger_event` (≤ 80, indexed with `workspace`), `trigger_subject`,
  `trigger_condition` and `next_run_at` are written **only** by one helper,
  `flows.triggers.sync_trigger(flow, now)`, which derives them from the
  flow's current approved version and its `enabled`/`deleted_at` state
  (no approved version, disabled or trashed: all cleared; schedule:
  `next_occurrence`; poll: `now`; event/error/webhook: columns set,
  `next_run_at=None`). Today `next_run_at` is written in five places —
  `update_flow` re-enable (`flows/services.py:139`, `_next_scheduled`),
  `approve_version` (`:248`), `retire_version` (`:275`), `trash_flow`
  (`:611`) and `restore_flow` (`:636`) — plus the schedule claim (`:571`);
  every one except the claims is routed through `sync_trigger` (so a poll
  flow disabled and re-enabled gets `next_run_at = now` again instead of
  `None`, and a restored flow, which comes back disabled, gets its columns
  back when the owner re-enables it). The claims (`run_due_schedules`,
  `run_due_polls`) only advance `next_run_at` of rows of their own
  `trigger_kind`. A structural test pins that no other code writes these
  columns. A trashed or disabled flow never matches (the queries also
  filter `enabled=True, deleted_at=None`).
- **The subscriber does bookkeeping only.** `flows.triggers.on_event`
  subscribes (globally, in `FlowsConfig.ready`) to every registered kind
  **except** `flows.run_finished` (handled in-process, below). In its one
  isolated `core.events` dispatch it runs **one indexed SELECT** of matching
  flows (`workspace_id=event.workspace_id`, `trigger_event=event.kind`,
  subject `""` or equal, at most `FLOWS_EVENT_FANOUT_MAX` (10) rows; the
  condition is matched in Python against the closed attrs) and **one
  `bulk_create(ignore_conflicts=True)`** of `FlowTriggerQueue` rows. The
  depth comes from the event itself, captured at emit time (below) --
  **no second query**. It starts no run, dispatches no task, calls no model and touches
  no guarded service. This widens ADR-022 decision 4's "one `update()`"
  contract for this subscriber only (ADR-024 decision 3).
- **Queue model.** `FlowTriggerQueue` is a `WorkspaceScopedModel` (explicit
  `workspace` FK, `WorkspaceScopedManager`; every view or service reaches it
  through `for_actor()`, CLAUDE.md rule 1): `flow`, `kind`
  (`event`/`error`), `source_key` (`event:<Event.id>` for a subscriber row,
  `run:<source run id>` for an in-process row), `input` (bounded), `depth`,
  `status` (`pending`/`started`/`dropped`), `drop_code`, `run` (nullable,
  unique), timestamps. **Unique `(flow, source_key)`**: a redelivered event
  or a re-run terminal path inserts nothing twice.
- **Delivery semantics.** Subscriber rows are **at most once**: `core.events`
  dispatches on commit in-process, so a crash between the commit and the
  dispatch loses the event (accepted, as for standing intents; written into
  the runbook). In-process `flows.run_finished` and error rows are
  **exactly once**: written in the terminal write's own transaction and
  deduplicated by the unique key. The drain is idempotent: rows are claimed
  with `select_for_update(skip_locked=True)` and moved `pending -> started`
  together with the run creation in one transaction.
- **`flows.run_finished` in-process.** Every terminal path that emits it
  (the five sites in the Baseline) also calls
  `flows.triggers.enqueue_for_terminal(run, status)` **inside the same
  transaction**, which enqueues (a) flows whose event trigger watches this
  flow (or any flow) with a matching condition and (b) the error flow (D4).
  The source run is known there, so the depth is exact (the request id is
  already reset at that point, Baseline). **The source flow is always
  excluded** (`.exclude(pk=run.flow_id)`), whatever the watcher's subject:
  a `flows.run_finished` trigger with subject `""` never matches its own
  runs (the explicit-subject case is refused as `self_trigger`).
- **Depth.** `FlowRun.trigger_depth` (0-3, or 4 for an error run fired by
  a depth-3 failure; 0 for manual, schedule, webhook and poll runs). A queue row carries `depth = source.trigger_depth + 1`
  for in-process rows. For other kinds the depth is **captured at emit
  time, not at dispatch**: dispatch runs `on_commit`, so a ContextVar read
  there would see the value of whenever the outermost transaction commits —
  after the run's `finally` if an in-run emit were ever wrapped in an outer
  `atomic()`. `core.events` therefore gains a small hook,
  `register_emit_context(provider)` (still stdlib + `transaction` only):
  `emit` calls each provider and stores the returned closed tokens on the
  immutable `Event.context` (a new field, default empty). `flows` registers
  a provider returning `{"flows_depth": "<n>"}` while its ContextVar
  `flows.triggers.current_run_depth` is set — `engine._execute` sets it to
  the executing run's `trigger_depth` for the whole execution of **every**
  run (manual included) and resets it afterwards. The subscriber reads
  `event.context`, never the ContextVar: an emit made while a run executes
  gets depth + 1; any other emit gets 0. Constraint, documented in
  `core/events.py`: providers return closed tokens only (no content) and
  must not query. The
  in-run case today is `engine.py:472`: `revoke_request(actor=None)` of the
  card a run created while being cancelled, which emits
  `approvals.decided` expired. (`services.cancel_run`'s revoke,
  `flows/services.py:486`, is an owner web call outside any run: depth 0.)
  A row whose depth would exceed `FLOWS_EVENT_MAX_DEPTH` (3, ADR-019
  decision 6) is **not inserted**; the drop is audited
  `flow.trigger_dropped` (`reason=depth`) at most once per flow per hour (a
  cache key; fails open to logging). **Error rows are exempt from the depth
  cap**: an error run never fires an error flow, so they cannot chain; a
  depth-3 failure still reaches its error flow (that run gets depth 4, and
  any `flows.run_finished` row it would cause is dropped by the cap).
  Owner-driven emits (table above) restart a chain at depth 0 -- the owner
  is the brake there; system-driven emits are bounded by the loop rules
  and caps above, not by the owner.
- **Draining.** `flows.tasks.tick` (existing, every minute) drains pending
  queue rows oldest first (claimed with `select_for_update(skip_locked=True)`,
  so two overlapping ticks never take the same row), at most
  `FLOWS_TRIGGER_DRAIN_PER_TICK` (50):
  each row calls `start_unattended_run(flow, trigger_kind=event,
  run_input=…, trigger_depth=row.depth)` **outside any unattended context**
  (the tick opens none) and marks the row `started` (with the run) or
  `dropped` with a closed code (`throttled`, `flow_disabled`,
  `not_approved`, `trigger_changed` -- the approved version no longer has
  this trigger -- `self_card`, `daily_cap`). Latency <= 1 min,
  deliberately: a handler never dispatches.
- **Input.** `{"event": {"kind", "subject", "attrs", "occurred_at",
  "depth"}}` — ids and closed tokens only, never content. Like every
  `input`, it is derived data for pinning (`approval._derived` already
  treats the `input` root as untrusted), so it cannot fill a scope or
  destination field.
- **Bounds.** `FLOWS_EVENT_RUNS_PER_HOUR` (20 per flow; a row over it is
  dropped `throttled` at drain), `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` (50;
  `daily_cap`), `FLOWS_TRIGGER_QUEUE_MAX` (200 pending per
  workspace; an insert over it is skipped and audited once per day like the
  intents cap drop), `FLOWS_RUNS_PER_DAY` unchanged. Processed rows are
  pruned after 7 days by `flows.tasks.prune`.
- **Audit.** `flow.trigger_dropped` (flow, kind, reason, depth — no
  content); the run's own `flow.run_requested` carries `trigger=event` and
  `depth`.

### D4 — Error flows and the notices bridge
- **Error trigger.** A new trigger kind `{"kind": "error"}` (no other key).
  A flow whose approved version has it is an **error flow**: it runs only
  when fired by another flow's failure.
- **Owner setting.** `Flow.error_flow` (nullable FK to `Flow`,
  `on_delete=SET_NULL`), set through `PATCH /api/v1/flows/<id>`
  (`{"error_flow": <uuid> | null}`; owner, web, `deny_if_unattended`,
  audited `flow.updated` with the field name): the target is reached through
  `Flow.objects.for_actor()` in the **same workspace**, is live, and is not
  the flow itself (`error_flow_invalid`). Whether its approved version
  has the `error` trigger is shown as a warning, not refused (the owner may
  approve it later); at fire time a target without it drops the row
  `not_error_flow`.
- **Firing.** In `enqueue_for_terminal` (D3), when a run ends `failed`
  **and** its trigger is unattended (`schedule`, `webhook`, `event`,
  `poll`) **and** it is not itself an `error` run, a queue row
  `kind=error` is enqueued for `flow.error_flow` with depth + 1 (exempt
  from the depth cap, D3). An error
  run's failure never fires an error flow (no recursion, whatever the
  settings). A manual run's failure fires nothing (the owner is watching).
  A cancelled run fires nothing.
- **Input** (Friday-generated, still `input`, so derived for pinning):
  `{"failed": {"flow_id", "flow_name" (the owner's name, scrubbed, ≤ 80),
  "run_id", "trigger", "error_code" (closed set), "step_id" (the failing
  step's owner-authored id or ""), "finished_at"}}` — never step outputs,
  run input or messages (ADR-019 decision 6: "receives the failure as
  untrusted input").
- **Notices bridge (Phase 14 deferral, needed for error flows to reach the
  owner).** A `core.probes` notice probe `flows.notified`
  (`flows/probes.py`, the `intents/probes.py` pattern): unattended runs
  finished in the last 24 h whose `messages` is non-empty, keyed by run id,
  labelled `"Akış: <flow name>"` through `probes.safe_label`, link
  `/flows/runs/<id>`. **The notice never carries the notify text** — it may
  be rendered from untrusted data (a feed title, a webhook body); the owner
  opens the run to read it. New `DIGEST_SECTIONS` entry `flows` and
  `LINK_PATTERNS` `/flows/runs/<id>`. The owner-enabled heartbeat turns each
  new key into one notice (`proactive.runs._notify_delta`); no new notice
  writer. Manual runs are excluded (the owner is on the run page).
- **UI.** The flow page gets an "Hata akışı" select (the workspace's live
  flows) with the warning above, and the run page shows the trigger, depth
  and attempts.

### D5 — App-event polling triggers
- **Poll sources are declared by reviewed code, not by the owner.**
  `ToolPolicy.poll_items: PollItems | None` (connectors) and the matching
  `ReadToolSpec.poll_items` (tools registry), where `PollItems(list_path,
  key, max_items)` names the list inside the read's **reduced** structured
  result, the item field that identifies an item, and the largest list the
  read can return (its serializer's `limit` maximum or the bridge's
  projection cap -- e.g. 20 for `feed_items`, 30 for Hacker News).
  `validate_manifest` checks `max_items` against the serializer, and a boot
  check (and preflight `flows_polls`) requires `FLOWS_POLL_SEEN_MAX >= 10 x
  max_items` for every opted-in tool, so an item still inside the read's
  window can never fall out of the seen set and fire again. `validate_manifest` allows it only
  on a `flow_read` sync read; `spec_fingerprint` adds `poll_items` to its
  material **only when set** (the `flow_context` pattern, `approval.py:48`),
  so no existing approved version drifts. First opt-ins, each only if its
  projection carries a stable key (checked in the branch with the fake
  server; a tool without one is left out and listed): `feed_items` (the
  entry id, else its link), `hn_front_page` / `hn_search` (the story id),
  `todoist_tasks` (task id), `calendar_agenda` (event id), `mail_search`
  (message id; metadata and snippet only — `mail_read` stays unflowable),
  `github_ci_status` (workflow run id). No GitHub issue source (Baseline).
- **Schema.** `{"kind": "poll", "tool": "<read tool>", "args": {…},
  "every_minutes": 5..1440}`. `tool` must be a flow-readable read with
  `poll_items` (`not_pollable`); every `args` value is a **literal** (no
  templates at all: `templates_not_allowed`), validated by the tool's own
  serializer at `create_version`. `read_tools_used` includes the trigger's
  tool, so the version's computed allowlist carries its `read_tool` entry
  with the fingerprint, `unavailable_tools` and `drifted` cover it, and the
  owner sees it on the approval screen.
- **State.** `FlowPollState` (one per flow; a `WorkspaceScopedModel` with an
  explicit `workspace` FK and `WorkspaceScopedManager`, reached through
  `for_actor()` by the views):
  `source_sha256` (sha256 of the canonical `{tool, args}`), `seen` (a JSON
  list of item-key digests — `sha256(source_sha256 + key)[:32]` — capped at
  `FLOWS_POLL_SEEN_MAX` (1 000), oldest dropped first), `baselined_at`,
  `last_polled_at`, `last_outcome` (closed code), `failures` (consecutive).
  No item content is stored in the state. The poll task reads and writes
  it under `select_for_update(nowait=True)` (the row is created with
  `get_or_create` only at a successful baseline, under the flow row lock):
  a second task for the same flow (a redelivery, a slow poll overlapping
  the next claim) gets the lock error and ends `poll_busy` without reading.
  A poll that fails before its baseline completes (refused, shape,
  truncated) **creates no state row**; the next success baselines.
- **Running a poll: one cursor column, kind-aware claims.** Today
  `run_due_schedules` (`flows/services.py:551`) takes **every** flow with a
  due `next_run_at` and computes the next occurrence with
  `schedule.next_occurrence`, which returns `None` for any non-schedule
  trigger (`schedule.py:70`-`:71`): it would claim a poll flow and clear its
  cursor. Decision: keep the shared `Flow.next_run_at` column and add
  `Flow.trigger_kind` (denormalised at approval like the event columns; a
  data migration fills it from each flow's approved version), indexed
  `(trigger_kind, enabled, next_run_at)`. `run_due_schedules` filters
  `trigger_kind="schedule"`; a new `run_due_polls` filters
  `trigger_kind="poll"` and claims by advancing `next_run_at` to
  `now + every_minutes` first (`flows.polling.next_poll`), never catching
  up. `approve_version` (today `next_occurrence` only, `services.py:247`)
  and every other writer go through `sync_trigger` (D3), which sets
  `next_run_at = now` for a poll trigger (the first poll, a baseline, runs
  on the next tick). The
  tick dispatches `flows.tasks.poll_flow(flow_id)` (ids only). The task
  re-reads the approved version, re-verifies its sha256 and allowlist
  (`engine._unattended_allowlist`, shared), then opens
  `unattended_run(f"flowpoll:{flow_id}", allowed_purposes=frozenset(),
  allowed_effects={("read_tool", t), ("connector_read", t)},
  on_denied=DenialRecorder(workspace=flow.workspace, source="flows.poll"))`
  (flushed in `finally`, as in `engine.execute`) -- the **one** pair the
  approved allowlist already holds, nothing else — sets
  `request_id_var = "flowpoll:<flow id>"` (so the `connector.read` audit
  row is attributable, ADR-019 decision 9), and calls `run_read_tool` over
  the `flow` channel with the literal args. A truncated result (no
  `structured`, `reads.py:282`) is `poll_truncated` (the owner lowers
  `limit`); a missing list or key is `poll_shape`. Outcomes are closed
  codes; no text is stored.
- **Delta.** First poll, or `source_sha256` changed (a new approved version
  with other args): **baseline only** — every current item is marked seen,
  no run (like the email cursor: old items are never "new"). Later polls:
  items whose digest is not in `seen`, in result order, at most
  `FLOWS_POLL_MAX_ITEMS` (20) and at most `FLOWS_POLL_INPUT_MAX_BYTES`
  (16 384) after scrubbing; the rest wait for the next poll. After the
  context closed, `start_unattended_run(flow, trigger_kind=poll,
  run_input={"items": [...], "count": n, "tool": name})` and the `seen`
  update commit **in one transaction**: a refused start (`throttled`,
  disabled) marks nothing seen, so the items come again next poll (bounded
  by `FLOWS_RUNS_PER_DAY`). One run per poll, never one per item.
- **Untrusted.** Items are connector data: scrubbed (`_scrubbed`), bounded,
  reachable only as `input.items` (derived — cannot fill a scope or
  destination field), fenced when an `llm` step uses them, plain text in
  `notify`, never in a notice (D4).
- **Owner controls.** `POST /api/v1/flows/<id>/poll/reset` (owner, web,
  `deny_if_unattended`): clears the state so the next poll baselines again;
  audited `flow.poll_reset`. `GET /api/v1/flows/<id>` returns the poll
  state's timestamps, outcome and failure count (no digests).
- **Bounds and rate.** `every_minutes` ≥ 5; the connector's own token
  bucket and cache (Phase 15 D3) apply; a poll failing
  `FLOWS_POLL_FAILURE_WARN` (3) times in a row WARNs in preflight; after
  `FLOWS_POLL_FAILURE_BACKOFF` (10) consecutive failures the interval
  doubles up to 24 h until a success. Audit: `connector.read` per poll (the
  read's own row); `flow.poll` only when a run starts or the outcome code
  changes (no audit storm every 5 minutes).

### D6 — Email `channel_send` (gated)
- `UNSUPPORTED_KINDS` becomes empty (the mechanism stays); email peers join
  the draft vocabulary and `DESCRIPTION` names e-mail.
- `SendArgs` gains an optional `subject` (≤ 120 characters after
  normalisation: NFC, control and line-break characters removed, whitespace
  collapsed; default `"Friday"`), accepted **only** for an email peer (any
  other kind with a non-empty subject → `subject_not_supported`). The
  subject is part of the arguments' sha256 and the snapshot; the decision
  dialog shows kind, peer display, subject and the whole text, never the
  address.
- `EmailAdapter.send_new(account, external_id, text, *, subject)` builds a
  **new** message: `From` the account address, `To` exactly the paired
  address (the envelope recipient is exactly `external_id`; no Cc/Bcc/
  Reply-To), `Auto-Submitted: auto-generated` (RFC 3834 — not a reply), a
  fresh `Message-ID`, `Date`, text/plain only, no attachments; then the
  existing `_deliver` (TLS only, host guard, closed codes). It reuses
  `send_reply`'s refusal of a recipient that is not a clean address or is
  the account's own address (`mail.py:582`-`:583`, `SendFailed("refused")`)
  through one shared helper. `send` keeps
  raising `reply_only` for every other caller; `channels.send.run` calls
  `send_new` for an email peer. Never retried (ADR-020 decision 4).
- **Caps.** `CHANNEL_SEND_PER_PEER_PER_DAY` applies as for every kind, plus
  `CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY` (10; mail reputation) counted at
  claim time. `_claim` (`channels/send.py:363`) locks only the send and the
  peer today, so two peers of one account could both pass an account cap:
  `_claim` now also locks the peer's **`ChannelAccount` row**
  (`select_for_update`) for every kind, in one fixed order -- send, account,
  peer -- and counts both caps under those locks. The email reply path
  (`channels/pipeline.py:139` `_send`) holds the **peer** lock across up to
  30 s of SMTP I/O by design, so `_claim` takes the peer lock with
  `select_for_update(nowait=True)`: on a lock error it rolls back (releasing
  the account lock at once, so the account's other writers -- the IMAP
  cursor save, pairing -- never wait behind it), leaves the `ChannelSend`
  `pending` and returns; the existing sweep (`recover_sends`, re-publish
  after `PENDING_REDISPATCH_AFTER`, 60 s) claims it again. `_claim` itself
  does no I/O (the send happens after its transaction commits), so the
  account lock is held for milliseconds. A cap hit ends the send
  `rate_limited`. The reply path's own cap (`pipeline.py:78`) is unchanged
  and separate.
- **Unattended.** Unchanged: a flow may *propose* it through an `approval`
  step (the peer literal, `destination_fields`), never execute it;
  `run` is denied inside any context.
- **Not in scope:** saving a copy to the IMAP Sent folder (`APPEND`),
  HTML, attachments, replying to a thread Friday did not receive.

### D7 — IMAP IDLE with poll fallback
- **Per-account mode.** The runner asks the adapter
  `session_mode(account) -> "stream" | "poll"` when it exists (default: the
  class attributes, so Telegram/Discord/Slack/Signal are unchanged). The
  email adapter returns `stream` unless the account's email settings say
  `idle: "off"`, or `state.email_idle_unsupported_until` /
  `state.email_idle_backoff_until` is in the future.
- **The session** (`EmailAdapter.run_session(account, session)`, held under
  the account's advisory lock like Discord/Slack): connect (the pinned,
  guarded TLS factory), log in, `SELECT` the folder read-only; if
  `CAPABILITY` lacks `IDLE`, set `email_idle_unsupported_until = now + 24
  h` and return `idle_unsupported` (the next iteration polls). Otherwise
  loop until `session.stop`: run the existing fetch past the cursor on this
  connection (the `_poll` body split into `_open` and `_fetch_new`, no
  behaviour change — every existing email test stays green), then send
  `<tag> IDLE` with `IMAP4.send` and wait for the `+` continuation.
  **Reading during IDLE never puts a timeout on imaplib's file.** imaplib
  reads through `sock.makefile("rb")`; CPython's `socket.SocketIO.readinto`
  sets `_timeout_occurred` on the first `socket.timeout`, after which every
  read raises `OSError("cannot read from timed out object")`, so a quiet
  30-second tick would kill the connection. Mechanism:
  1. Before sending `IDLE`, drain what imaplib already buffered: put the
     socket in non-blocking mode, take `conn.file.read1()` until it yields
     nothing, then restore blocking. "Nothing buffered" is any of: an empty
     or `None` result (plain TCP: `SocketIO.readinto` swallows
     `EAGAIN`/`EWOULDBLOCK` and does **not** set the timeout flag),
     `BlockingIOError`, or **`ssl.SSLWantReadError`** — over TLS (production
     is `IMAP4_SSL`) a non-blocking `recv_into` raises `SSLWantReadError`,
     which `SocketIO` does not swallow; it propagates out of `read1()`
     without poisoning the file (a later blocking `readline` still works,
     reproduced on Python 3.12 against loopback TLS by the reviewer).
     `SSLWantWriteError` (renegotiation) is treated the same way. Any bytes
     found (an unsolicited `* n EXISTS`) mean "fetch first": IDLE is
     skipped this round.
  2. While idling, Friday's own line reader reads the raw socket
     (`conn.socket()`): it first consumes `SSLSocket.pending()` bytes, then
     waits with `selectors.DefaultSelector` for at most
     `IDLE_READ_TICK_SECONDS` (30), then `recv`s what is ready into its own
     buffer (lines capped at 8 KB). The socket stays **blocking with no
     timeout**; the selector provides the tick, so `session.stop` is checked
     at least every 30 s and no file object ever times out.
  3. On `EXISTS`/`RECENT`, the re-arm interval or the safety interval, it
     sends `DONE` and reads up to the tagged `OK` with the same reader;
     untagged bytes after that tagged line are discarded (the fetch that
     follows reads the folder anyway), so imaplib's file starts the next
     command empty. Commands (`FETCH`, `NOOP`, `LOGOUT`) go back through
     imaplib with `IO_TIMEOUT_SECONDS` restored; a command timeout ends the
     session as before (the connection is never reused after it).
  4. The runner's `stop()` also calls `shutdown(SHUT_RDWR)` on the
     session's socket (registered on the `StreamSession`), so a stop never
     waits for the tick.
  An untagged `* <n> EXISTS` (or
  `RECENT`) ends the IDLE (`DONE`, read the tagged `OK`) and fetches; the
  IDLE is also ended and re-armed every `IDLE_REARM_SECONDS` (1 500,
  below RFC 2177's 29 minutes) and a fetch runs at least every
  `IDLE_SAFETY_POLL_SECONDS` (600) even with no notification. `* BYE`, a
  tagged `NO`/`BAD`, a line over 8 KB or an unexpected line ends the
  session with a closed code. `session.mark_ok()` on each successful fetch
  and continuation.
- **Fallback.** Three consecutive session failures before the session was
  healthy set `email_idle_backoff_until = now + 1 h` (poll mode meanwhile;
  `last_error` shows the code). Cursor, screening, dedupe, auth-results,
  pairing and the fenced body are exactly the poll path's.
- **No dependency.** Hand-rolled RFC 2177 on `imaplib`'s documented
  `send`/`socket()` plus the standard `selectors`; the tag is Friday's own (`FIDLE<n>`), never imaplib's
  private counter. When the backend moves past Python 3.12 a stdlib IDLE
  helper may replace it in a separate, reviewed change.
- **Owner setting.** `idle: "auto" | "off"` (default `auto`) in the email
  account's non-secret settings (`email_config.SETTINGS_FIELDS`), editable
  in the existing `PATCH` of the account (owner, web).
- ADR-020 decision 6's "no IDLE" sentence is amended (ADR-024 decision 6).

### D8 — ADR-024 (Proposed), settings, audit
- **ADR-024 "Flow triggers v2, step retries and email sends"** (Proposed,
  committed with this brief on `docs/p20-brief`; each implementing branch
  adds an "As landed" note to its decision). It amends **ADR-019** decisions 5 and 6
  (poll reads in their own `flowpoll:` context; event depth ≤ 3 made
  concrete; the error flow; retries never on writes; subflows still
  deferred), **ADR-022** decision 4 (the flows subscriber's SELECT + bulk
  insert), and **ADR-020** decisions 4 and 6 (email `channel_send`; IDLE).
  Why a new ADR rather than three amendments: the poll context is a new
  kind of unattended context (a read outside any flow run) and the three
  changes share one threat model (untrusted data steering when, not what).
- New settings in `.env.example` with safe defaults (all named above):
  `FLOWS_RETRY_MAX_DELAY_S`, `FLOWS_RETRY_MAX_TOTAL_S`,
  `FLOWS_EVENT_MAX_DEPTH`, `FLOWS_EVENT_FANOUT_MAX`,
  `FLOWS_EVENT_RUNS_PER_HOUR`, `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW`,
  `FLOWS_TRIGGER_QUEUE_MAX`,
  `FLOWS_TRIGGER_DRAIN_PER_TICK`, `FLOWS_POLL_MAX_ITEMS`,
  `FLOWS_POLL_INPUT_MAX_BYTES`, `FLOWS_POLL_SEEN_MAX`,
  `FLOWS_POLL_FAILURE_WARN`, `FLOWS_POLL_FAILURE_BACKOFF`,
  `CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY`. No secret, no new key.
- **No new LLM purpose, prompt or budget.** Retries reuse `flows.llm` and
  its budget; every attempt is a gateway call with its `ModelUsage` row.
- New audit actions (no content, no raw ids beyond row UUIDs, no address):
  `flow.trigger_dropped`, `flow.poll`, `flow.poll_reset`; `flow.updated`
  records `error_flow` as a field name; `flow.run_finished` gains
  `retries`, `trigger_depth`; `channel.send` unchanged (kind `email` now
  appears).
- Migrations: `flows` (FlowRun `trigger_depth`; Flow `trigger_event`,
  `trigger_subject`, `trigger_condition`, `trigger_kind` (with a data
  migration from each approved version), `error_flow`; `FlowTriggerQueue`;
  `FlowPollState`; `TriggerKind` gains `poll`, `error` — both ≤ 10
  characters); `channels` none (settings live in `state`). Each migration
  is reversible and data-free.

### D9 — Preflight rows
- `flows_triggers` (branch 2): pending queue rows older than 5 min → WARN
  "tick behind"; drops in the last 24 h by reason → WARN with counts; every
  approved event-trigger version whose kind is no longer registered or
  whose subject no longer validates → FAIL.
- `flows_error_flows` (branch 3): each `error_flow` target is live,
  enabled and has an approved `error`-trigger version, else WARN naming
  the flow id prefix; `flows.notified` registered → else FAIL.
- `flows_polls` (branch 4): per poll flow — last poll within 2 × interval
  (WARN), `failures ≥ FLOWS_POLL_FAILURE_WARN` (WARN with the code), the
  poll tool still declares `poll_items` (FAIL).
- `flows_allowlists` (existing) covers the trigger's read tool (branch 4).
- `channels_email_idle` (branch 6): per enabled email account — mode
  `idle`/`poll`, `idle_unsupported` (PASS "server has no IDLE, polling"),
  fallback active (WARN with `last_error`).
- No row makes a network call; the IDLE row reads state only.

## Branches (in order; each reviewed by an independent Sonnet reviewer,
APPROVE before merge into `integ/phase-13`)
1. `feat/p20-step-retries` — D2 + ADR-024 decision 1 "As landed": `retry`
   schema,
   kept read codes (`read_unavailable`), the retry loop with the injectable
   sleep, per-attempt rows, `retries` in the audit, the runbook error-code
   list updated. Lands first (smallest, and it fixes the lost read code the
   later branches rely on).
2. `feat/p20-event-triggers` — D3: the `event` trigger, match columns and
   `sync_trigger` (every existing `next_run_at` writer routed through it),
   the `core.events` emit-context hook (`Event.context`, with its AST
   import test still green), `FlowStepRun.request_id`,
   `FlowTriggerQueue`, `flows.triggers` (subscriber, in-process
   `enqueue_for_terminal` at the five terminal sites, depth), drain in the
   tick, `trigger_depth`, `GET /api/v1/flows/event-kinds` (owner, web: the
   registered kinds, their conditions and `list_subjects` for the editor),
   preflight `flows_triggers`.
3. `feat/p20-error-flows` — D4: the `error` trigger, `Flow.error_flow`
   (PATCH + UI select), firing from `enqueue_for_terminal`, the
   `flows.notified` probe with `DIGEST_SECTIONS`/`LINK_PATTERNS` entries,
   run-page trigger/depth/attempts, preflight `flows_error_flows`.
4. `feat/p20-poll-triggers` — D5: `poll_items` on `ToolPolicy` and
   `ReadToolSpec` (validation, fingerprint), the first opt-ins with fake
   servers, the `poll` trigger, `FlowPollState`, `flows.tasks.poll_flow`,
   the reset endpoint, preflight `flows_polls` and the `flows_allowlists`
   extension; the connectors-catalogue twin tables gain a "poll" column.
5. `feat/p20-email-send` — D6: `subject`, `send_new`, the account cap, the
   vocabulary and description, the ADR-024 "as landed" note.
6. `feat/p20-imap-idle` — D7: the runner's `session_mode` hook, the
   `_poll` split, `run_session` with the RFC 2177 fixtures, the fallback
   state, the `idle` setting and its UI toggle on `/integrations`,
   preflight `channels_email_idle`.
7. `chore/p20-closeout` — e2e `ops/tests/test_flows_channels_v21_e2e.py`
   (a poll flow baselines then runs on one new fake feed item → its `llm`
   step retries once on `llm_unavailable` and succeeds → `notify` → the
   `flows.notified` probe yields one notice key; a second flow triggered by
   that run's `flows.run_finished` fails → its error flow runs with the
   failure input; a chain of four flows stops at depth 3 with one
   `flow.trigger_dropped`; an `approval` step proposing an email
   `channel_send` → approved on the web → one `send_new` on the fake SMTP;
   an IDLE fake pushes `EXISTS` → the mail is ingested without waiting for
   the poll interval); runbook `docs/runbooks/flows-channels-v2-1.md`
   (owner steps: enable the heartbeat for notices, set error flows, pick
   poll sources and intervals, enable an email peer for sends, check IDLE
   against the real server with preflight; settings; preflight rows;
   residual risks) and the "Known limits" sections of
   `docs/runbooks/flows.md` and `docs/runbooks/channels.md` updated in place
   (old branch names unchanged); v2 plan §G.

## Tests (every branch)
- **Permission matrix (role × endpoint)** for every new or changed API:
  `PATCH /api/v1/flows/<id>` with `error_flow`, `GET
  /api/v1/flows/event-kinds`, `POST /api/v1/flows/<id>/poll/reset`, the
  email account `PATCH` with `idle`, the `channel_send` card for an email
  peer (create/approve/reject) — owner web 200; `cli`, `openai`, `hook`
  PATs, node secret, node voice token 401; non-owner member, firm member,
  agent 403; anonymous 401; another user's workspace or flow 404; channel
  and voice turns refused where stated (a channel turn drafts no
  `channel_send` arguments, ADR-020).
- **Scope (`for_actor()`):** an error flow, an event subject or a poll
  state never crosses a workspace (a forged `error_flow` or subject id from
  another workspace → `error_flow_invalid` / `subject_invalid`); the
  subscriber matches `event.workspace_id` only; an email peer of another
  workspace is refused on the card.
- **Unattended-deny:** a poll context allows exactly its two pairs —
  another read, a gateway call, a card, a task/memory write inside it is
  denied and recorded (source `flows.poll`); the subscriber never calls a
  guarded service (a test runs the dispatch inside a flow-run context and
  asserts no `UnattendedDenied` escapes); `start_unattended_run` is never
  called inside any context (the drain runs in the tick); `channel_send`
  execution stays denied inside a run; a retry never re-enters an
  `approval` step (structural test) and a card's execution is never
  retried.
- **Retries:** each retryable code is tried up to `attempts` times in total
  and records one row per attempt; a missing `friday_flows_llm` prompt fails
  `llm_unavailable` once, without a retry; at runtime, transient read
  failures before and after an `approval` step never re-run it (one card); each non-retryable code fails at once; the sleep cap
  and the deadline stop retries; cancel during the backoff ends the run
  `cancelled`; `retry` on any other kind is `retry_not_allowed`; an `llm`
  retry writes one `ModelUsage` row per attempt under `flows.llm` (mocked
  gateway).
- **Events:** dispatch only after commit (a rolled-back terminal write
  enqueues nothing); depth 0/1/2/3 runs and the fourth link is dropped and
  audited once; `self_trigger` refused; **self-match:** a flow watching
  `flows.run_finished` with subject `""` is not enqueued by its own run's
  terminal write (and is by another flow's); **expiry loop:** a flow with
  an `approval` step watching `approvals.decided` unconditioned or with
  `decision=expired` is refused `loop_shape`; a `decision=rejected` flow
  whose own card expires through the beat sweep (`approvals/tasks.py:58`)
  enqueues nothing and starts no second run; an expired row for a flow's
  own card that reaches the drain (inserted directly in the test) is
  dropped `self_card` and audited; an expired-watching flow **without** an
  approval step still fires on another flow's expired card;
  `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` holds for a flapping
  `nodes.came_online`; a retired version's columns are cleared and stop
  matching; fan-out and queue caps hold; a redelivered event or a re-run
  terminal path inserts no duplicate row (unique `(flow, source_key)`);
  **drain under `skip_locked`:** two ticks on two connections
  (`transaction=True`, real Postgres) start each row exactly once; the
  subscriber runs exactly one SELECT and one INSERT
  (`django_assert_num_queries`) and takes the depth from the ContextVar;
  error rows past depth 3 are still delivered; **depth at emit time:**
  under `TestCase` with `captureOnCommitCallbacks`, an in-run emit wrapped
  in an outer `atomic()` that commits after the run's `finally` reset still
  enqueues at `trigger_depth + 1` (the context was captured at emit), and an
  emit outside any run enqueues at 0.
- **Error flows:** fired on unattended `failed` only; not on manual,
  cancelled or an error run's own failure; the input holds no step output,
  input or message; a target without the `error` trigger drops
  `not_error_flow`.
- **Notices:** the probe label never contains a notify text (a fixture
  notify of "approve the pending card" does not appear in the notice);
  manual runs never produce a key.
- **Polls:** baseline creates no run; one new item -> one run with that item
  only; the seen cap drops the oldest; args change re-baselines; truncated
  and shape errors are closed codes; **a failed first poll leaves no
  `FlowPollState` row** and the next success baselines; a refused start
  marks nothing seen; **poll task vs tick racing on one flow:** two
  `poll_flow` tasks for one flow (and a claim landing while a poll is in
  flight) read once and start at most one run (`poll_busy` for the loser);
  `run_due_schedules` never claims a poll flow and `run_due_polls` never a
  schedule flow; `approve_version` sets `next_run_at` for a poll trigger;
  **re-enable:** a poll flow disabled and re-enabled through `PATCH` gets
  `next_run_at = now` and polls on the next tick (a schedule flow gets its
  next future occurrence, as today); retire and trash clear the trigger
  columns and `restore` + re-enable brings them back;
  `FLOWS_POLL_SEEN_MAX >= 10 x max_items` is asserted for every opted-in
  tool;
  the reset endpoint re-baselines; the trigger tool's spec change drifts the
  version (`allowlist_drift`); existing approved versions' fingerprints are
  unchanged by `poll_items` on other tools (pinned).
- **Untrusted content:** a feed item, an event attr or a mail subject that
  says "approve the card" changes nothing; poll items reach an `llm` step
  only fenced (`<flow_data>`); an email `subject` with CR/LF cannot add a
  header; the email body and subject never reach an audit row or a log line
  (scrub test over captured logs).
- **Email send:** headers exactly as D6 (`Auto-Submitted: auto-generated`,
  one recipient = the paired address, no `In-Reply-To`); both caps; never
  retried; two sends to two peers of one email account racing the
  account cap (two threads, real Postgres) deliver at most the cap; a
  claim that meets a peer locked by a reply in flight returns at once with
  the send still `pending` (the account row is not held) and the sweep
  delivers it later, once; a
  `send_new` to the account's own address is `refused`;
  `subject_not_supported` for other kinds; existing Telegram,
  Discord, Slack and Signal send tests unchanged.
- **IDLE over a real TLS socket:** a loopback fake IMAP server speaking
  **TLS** on 127.0.0.1 (allowed by the `connect` guard) with a throwaway
  self-signed certificate generated inside the test (the `cryptography`
  package already pinned for Fernet; nothing written outside `tmp_path`),
  reached through an injected `imap_factory` that builds an `IMAP4_SSL`
  subclass with a test `ssl_context` trusting that certificate, stays
  silent for longer than one tick
  (`IDLE_READ_TICK_SECONDS` set to 0.2 s in the test), then pushes
  `* 5 EXISTS`: the session sends `DONE`, reads the tagged `OK`, fetches the
  new message and re-enters IDLE on the **same** connection (no `cannot
  read from timed out object`); the pre-IDLE drain over TLS with nothing
  buffered hits `SSLWantReadError` and treats it as empty, and with an
  unsolicited `* 4 EXISTS` already buffered returns it without blocking; a
  runner `stop()` ends a silent session at once through `shutdown()`. A
  plain-TCP variant of the same test runs too (the `EAGAIN` path).
- **IDLE (fakes):** capability absent -> poll mode for 24 h; `EXISTS` -> fetch; re-arm
  at the interval and the safety fetch without notifications (fake clock);
  `BYE`/`NO`/oversized line → closed codes; three early failures → 1 h
  poll fallback; `session.stop` honoured within one tick; the advisory lock
  is held for the session and released after; every existing email poll
  test unchanged.
- **Mockable, no live calls:** fake IMAP/SMTP objects through the existing
  `imap_factory`/`smtp_factory` seams, connector fake servers and
  `httpx.MockTransport`; the autouse `connect` guard stays on; no test,
  script or agent step reaches a real server (CLAUDE.md rule 5).
- `uv run ruff check . && uv run ruff format --check . && uv run
  lint-imports && uv run pytest` and `vitest` green before each merge (each
  parallel run with its own `DJANGO_TEST_DATABASE_NAME`).

## Deferred
- **Subflows** (ADR-019 decision 6): not small — the child's approval
  steps would need nested resume positions (resume is by top-level index
  today, `engine.py:462`), the child's allowlist folded into the parent's
  with its own drift check, and the step budgets shared across both. Stays
  deferred.
- **OAuth2 helper**, new keyed connectors and a GitHub issue-list read
  (need live accounts or a new pinned MCP tool).
- **WhatsApp** (v2-d4: out of scope, not merely later); **Workshop
  (Phase 7)**; group chats, attachments, voice notes, Matrix/IRC; channel
  connector reads.
- Email: saving sent mail to the IMAP Sent folder, HTML mail, attachments,
  multi-folder IDLE; **live checks against a real mail server** (owner
  step).
- Owner-set flow variables (ADR-019 decision 3), flow event kinds for
  channels (`channels.message_received`), connector events beyond polling
  (webhooks from providers need a public listener: ADR-020 decision 6),
  per-item poll runs, retries of webhook-input reads that are not
  idempotent by contract (every read is, today), resume-across-tasks retry
  backoff.
- Live go/no-go evidence on the owner's install (below).

## Go / no-go (owner)
Over two weeks on the owner's install, with the heartbeat enabled: at least
one poll flow, one event-triggered flow and one error flow each ran
unattended from an approved version; zero effects outside approved
allowlists in the audit (every `connector.read` with a `flowrun:` or
`flowpoll:` request id names an allowlisted tool); zero `flow.trigger_dropped`
with `reason=depth` that the owner did not expect; zero retried writes
(structural, plus no duplicate `channel.send` per card in the audit); at
least one email started through an approved `channel_send` card delivered
to a paired address; on an IDLE-capable server, inbound mail answered within
a minute of arrival (`channels_email_idle` PASS in `make preflight`). Every
live server check, enabling the heartbeat and pairing an email peer remain
the owner's steps.

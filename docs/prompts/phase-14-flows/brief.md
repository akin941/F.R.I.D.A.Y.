# Phase 14 — Flows (brief)

Status: written 2026-12-04 with the Friday v2 plan; revised the same day
after an independent review (REVISE)
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 14) and ADR-019
(Proposed). Integration branch: `integ/phase-13` (the owner renames it).

## Goal
An owner-authored automation engine in the n8n spirit — trigger → steps →
history — inside Friday's rules: the gateway door, the approval gate,
workspace scoping, deny-by-default unattended runs widened only by
ADR-019's per-version allowlist.

## Decisions
- **D1 App.** New kernel app `flows` (root package in import-linter). It
  may import `core`, `workspaces`, `accounts`, `audit`, `tools`,
  `ai_core`; `approvals` only from branch 2 (for the `approval` step,
  through `approvals.services.create_request`). No app imports `flows`
  except `assistant` (branch 5, drafts), `hud` and `ops`.
- **D2 Models.** `Flow` (workspace, name ≤ 80, description, enabled,
  created_by), `FlowVersion` (flow, number, definition JSON, sha256,
  status `draft|approved|retired`, effect allowlist JSON, approved_by,
  approved_at; immutable after creation except the status fields),
  `FlowRun` (workspace, flow, version, trigger kind, status
  `queued|running|waiting|succeeded|failed|cancelled`, error code from a
  closed set, started/finished, messages JSON, step count),
  `FlowStepRun` (run, step id, path, status, attempt, output JSON
  bounded by `FLOWS_STEP_OUTPUT_MAX_BYTES`, error code, duration).
- **D3 Definition schema v1** (strict; unknown keys refused):
  `{"schema": 1, "trigger": {"kind": "manual"}, "steps": [...]}`.
  Every step has `id` (`[a-z][a-z0-9_]{0,31}`, unique across the whole
  definition including nested steps, not a template root name), `kind`,
  optional `when` (a condition; false → the step is `skipped`). Kinds in
  branch 1:
  - `read` — `tool` (a registered, **sync**, context-free read tool:
    `mode="async"` and `accepts_context` tools are refused in v1),
    `args` (an object; nested objects and lists are rendered recursively;
    string values may be templates);
  - `transform` — `set` (object of field → template or literal);
  - `foreach` — `items` (a template resolving to a list), `as` (the loop
    variable name, default `item`; may not be `input`, `steps`, `now`),
    `steps` (nested; foreach depth ≤ 2); at most
    `FLOWS_FOREACH_MAX_ITEMS` iterations, the rest refused as
    `limit_exceeded`;
  - `notify` — `text` (template, ≤ 500 chars after rendering), recorded on
    the run's `messages` as plain text (branch 3 bridges it to notices).
  Conditions: `{"left": tmpl, "op": eq|ne|gt|ge|lt|le|contains|empty|
  not_empty, "right": tmpl|literal}` (`right` omitted for the unary ops).
  `eq`/`ne` compare JSON values; `gt/ge/lt/le` compare two numbers or two
  strings, any other pair is `false`; `contains` is substring for
  strings and membership for lists; `empty` is `null`, `""`, `[]` or
  `{}`. Static limits: ≤ `FLOWS_MAX_STEPS` steps in the definition,
  definition ≤ 32 KB. The version's sha256 is over canonical JSON
  (sorted keys, `(",", ":")` separators, UTF-8).
- **D4 Templates.** `{{ path | filter | filter:arg }}` only. Paths start at
  `input` (the run's input object), `steps.<id>` (a step's output), the
  foreach variable, or `now` (the run's start as an ISO 8601 string in
  `TIME_ZONE`). Segments are names or list indexes (`steps.prs.data.0`).
  Filters (closed): `length`, `upper`, `lower`, `trim`, `first`, `last`,
  `join:<sep>`, `default:<value>`, `truncate:<n>`, `json`, `keys`; an
  argument may be double-quoted (`join:", "`). No attribute access on
  Python objects, no calls, no `eval`. A missing path is `null`. A string
  that is exactly one template keeps the value's JSON type; a mixed
  string renders each template to text (`null` → empty). Step outputs:
  `read` → `{"text", "data", "truncated"}`; `transform` → the `set`
  object; `foreach` → `{"count", "results"}` where `results` is a list
  of each iteration's last step output; `notify` → `{"text"}`. A skipped
  step's output is `null`. Inside a `foreach`, `steps.<id>` of an inner
  step is the current iteration's output.
- **D5 Execution (branch 1: manual, attended).** `POST
  /api/v1/flows/<id>/runs` (owner, web) runs the flow's latest version —
  a draft may run manually while the owner is present; branch 2 restricts
  unattended runs to approved versions. The run executes in the Celery
  task `flows.tasks.execute_run` (payload: the run id only), as the
  owner; read steps use the web channel (an attended run, like a chat
  turn) and go through `tools.registry.run_read_tool` (the only sanctioned
  call site), so their audit rows, data classes and refusals are the read
  tool's own; each step runs inside an audit-correlation scope with the
  run id (ADR-019 decision 9). A refusal or error fails the step and the
  run with a closed code: `read_refused`, `read_failed`,
  `template_error`, `limit_exceeded`, `invalid_definition`, `timeout`,
  `unattended_denied` (an `UnattendedDenied` — a `BaseException` — caught
  by name per step and never swallowed by `except Exception`),
  `internal`. No exception text is stored. Each step's output is
  scrubbed (`memory.ingestion.scrubber.scrub_value`) and bounded by
  `FLOWS_STEP_OUTPUT_MAX_BYTES` (a `read` output drops `data` and cuts
  `text` first; any other oversized output fails as `limit_exceeded`).
  Runtime limits: `FLOWS_MAX_EXECUTED_STEPS` executed steps per run
  (every loop iteration counts) and `FLOWS_RUN_TIMEOUT_S` wall time,
  checked between steps; the Celery task has a hard time limit slightly
  above it, and a beat-free reaper on the next run request marks runs
  stuck in `running` past twice the timeout as `failed`/`timeout`.
  `FLOWS_RUNS_PER_DAY` per workspace: the run request is refused with
  429 (`throttled`) before a row is created.
- **D6 API (owner, web only; workspaces through `for_actor()`).**
  `GET/POST /api/v1/flows`, `GET/PATCH /api/v1/flows/<id>` (name,
  description, enabled), `POST /api/v1/flows/<id>/versions` (a new draft
  from a definition; validated; numbered under a row lock on the flow),
  `GET /api/v1/flows/<id>/versions`, `POST /api/v1/flows/<id>/runs`
  (`{"input": {...}}` optional, ≤ 8 KB), `GET /api/v1/flows/<id>/runs`,
  `GET /api/v1/flows/runs/<run_id>` (with step runs), `POST
  /api/v1/flows/runs/<run_id>/cancel` (queued/running → `cancelled`,
  checked between steps). Deleting a flow is ADR-009's trash move and
  lands with the UI (branch 4); branch 1 disables. Permission matrix
  (tests): owner web 200 (also in an owned firm workspace); `cli`,
  `openai`, `hook` PATs, node secret, node voice token 401; non-owner
  member, firm member, agent 403; anonymous 401; another user's
  workspace or flow 404.
- **D7 Audit.** `flow.created`, `flow.updated`, `flow.version_created`,
  `flow.run_requested`, `flow.run_finished` (status, error code, step
  count, executed steps — no content), `flow.run_cancelled`.
- **D8 Settings.** `FLOWS_MAX_STEPS` (50), `FLOWS_FOREACH_MAX_ITEMS`
  (100), `FLOWS_MAX_EXECUTED_STEPS` (500), `FLOWS_STEP_OUTPUT_MAX_BYTES`
  (16384), `FLOWS_RUN_OUTPUT_MAX_BYTES` (262144), `FLOWS_RUN_TIMEOUT_S`
  (300), `FLOWS_RUNS_PER_DAY` (200 per workspace); documented in
  `.env.example`.
- **D10 Notes from the plan review (round 2) for branch 2.**
  (1) `scope_fields`/`destination_fields` are new spec attributes; a tool
  that declares none fails closed — every argument counts as a scope
  field, so an untrusted derived value is refused — with a test.
  (2) Pinning blocks *approval* (and so unattended runs); it does not
  block creating a draft or an attended manual test run.
  (3) The audit-correlation scope lives in `core` (a ContextVar; branch 1
  reuses `core.context.request_id_var` with `flowrun:<id>`).
  (4) The `flow` channel is checked per run against the version's stored
  allowlist (a per-run check passed to the read path), never by mutating
  the module-level `READ_CHANNELS`.
  (5) After a `foreach` ends, `steps.<inner_id>` reads as `null`; use the
  foreach's own `results`.
- **D9 Later branches carry ADR-019 decisions 2–10** (allowlist with spec
  fingerprints, scope/destination pinning, card caps and the decision
  listener, the `flow` channel, context opened inside the task, subflow
  and error-flow pinning, event depth, webhook controls).

## Branches
1. `feat/p14-flows-core` — D1–D8, tests (schema, templates, engine,
   permissions role × endpoint, workspace isolation, audit).
2. Split in two (2026-12-04): `feat/p14-flows-approval` (2a) — version
   review/approve/retire with the echoed sha256 + allowlist hash, the
   computed allowlist with spec fingerprints and drift check,
   `ReadToolSpec.scope_fields` (fail-closed) and argument pinning,
   `deny_if_unattended(effect, subject=)` with `allowed_effects`;
   `feat/p14-flows-steps` (2b) — the `flow` channel (a read tool opts in
   by listing it; `run_read_tool` admits it only inside an allowlisted
   run), unattended execution from an approved version (sha + allowlist
   re-verified in the task, denials audited with source `flows.run`), the
   `llm` step (owner instruction literal, data fenced, personal-data
   providers only, purpose `flows.llm` with its own budget);
   `feat/p14-flows-cards` (2c) — the `approval` step, the decision
   listener and resume, card caps.
3. `feat/p14-flows-triggers` — schedule triggers (`every_minutes` 5–1440,
   or `at` HH:MM + `weekdays`, local time; no cron dependency) run by a
   `flows.tasks.tick` beat entry outside any proactive context, claimed by
   advancing `next_run_at` first, never catching up; signed webhooks
   (`POST /api/v1/flows/hooks/<id>`, HMAC-SHA256 over
   `"<timestamp>.<body>"`, 5-minute window, replay cache, body cap,
   per-flow rate, Fernet-encrypted secret under `FRIDAY_CREDENTIAL_KEY`,
   shown once); the version's trigger must match the run's; daily run
   retention. Deferred to a later branch: internal-event triggers,
   step retries/backoff, the error flow and the notices bridge.
4. `feat/p14-flows-ui` — `/flows` pages (implemented: list, JSON editor,
   version review with the allowlist and problems, approve by sha256 +
   allowlist hash, retire, on/off, manual run with input, run detail with
   steps and cancel, webhook secret shown once). The HUD `flows` line and
   the ADR-009 trash move for deletes (restore on `/trash`, retention
   purge in the daily prune; not part of `purge_trash`) landed in
   `feat/p14-flows-trash-hud`.
5. `feat/p14-flow-drafts` — the assistant drafts a definition (implemented
   as "Friday'e tarif et" on `/flows`: purpose `flows.draft`, prompt
   `friday_flows_draft`, `FLOWS_DRAFTS_PER_DAY`; the draft fills the
   editor and is never saved; chat-turn drafting is not built).
6. `chore/p14-closeout` — preflight rows (`flows_ai`, `flows_beat`,
   `flows_credential_key`, `flows_schedules`, `flows_allowlists`,
   `flows_recent_runs`), the API e2e (`flows/tests/test_e2e.py`), runbook
   `docs/runbooks/flows.md` (implemented).

## Go/no-go
≥ 3 real flows run for two weeks; zero effects outside approved
allowlists in the audit; every write went through a card.

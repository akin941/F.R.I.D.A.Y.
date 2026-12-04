# Phase 14 — Flows (brief)

Status: written 2026-12-04 with the Friday v2 plan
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
  Every step has `id` (`[a-z][a-z0-9_]{0,31}`, unique across the
  definition), `kind`, optional `when` (a condition; false → `skipped`).
  Kinds in branch 1:
  - `read` — `tool` (a registered read tool name), `args` (object whose
    string values may be templates);
  - `transform` — `set` (object of field → template or literal);
  - `foreach` — `items` (template resolving to a list), `as` (name),
    `steps` (nested, depth ≤ 2), at most `FLOWS_FOREACH_MAX_ITEMS`;
  - `notify` — `text` (template ≤ 500 chars after rendering), recorded
    on the run's messages.
  Conditions: `{"left": tmpl, "op": eq|ne|gt|ge|lt|le|contains|empty|
  not_empty, "right": tmpl|literal}`. Limits: ≤ `FLOWS_MAX_STEPS` steps
  in total, definition ≤ 32 KB.
- **D4 Templates.** `{{ path | filter ... }}` only. Paths start at
  `input`, `steps.<id>` (a step's output), `item` / the `as` name inside
  `foreach`, `now`. Filters (closed): `length`, `upper`, `lower`,
  `trim`, `first`, `last`, `join:<sep>`, `default:<value>`,
  `truncate:<n>`, `json`, `keys`. No attribute access to Python objects,
  no calls, no `eval`; outputs are JSON values. A missing path is
  `null`. A whole-string template keeps the value's type; a mixed
  string renders to text.
- **D5 Execution (branch 1: manual only).** `POST
  /api/v1/flows/<id>/runs` by the owner over the web runs the flow's
  latest version — in branch 1 a draft may be run manually (attended)
  for testing; branch 2 restricts unattended runs to approved versions.
  The run executes in a Celery task as the owner, channel web; read
  steps go through `tools.registry.run_read_tool` (the only sanctioned
  call site), so their audit rows, data classes and refusals are the
  read tool's own. A refusal or error fails the step and the run with a
  closed code (`read_refused`, `read_failed`, `template_error`,
  `limit_exceeded`, `invalid_definition`, `timeout`, `internal`); no
  exception text is stored. Each step's output is scrubbed and bounded.
- **D6 API (owner, web only, `for_actor()`).** `GET/POST /api/v1/flows`,
  `GET/PATCH/DELETE /api/v1/flows/<id>`, `POST /api/v1/flows/<id>/versions`
  (a new draft from a definition; validated), `GET
  /api/v1/flows/<id>/versions`, `POST /api/v1/flows/<id>/runs`, `GET
  /api/v1/flows/<id>/runs`, `GET /api/v1/flows/runs/<run_id>` (with step
  runs). Deleting a flow is a trash move like other owner deletes
  (ADR-009) — branch 1 may disable instead and leave trash to branch 4.
- **D7 Audit.** `flow.created`, `flow.version_created`,
  `flow.run_started`, `flow.run_finished` (status, error code, step
  count — no content).
- **D8 Settings.** `FLOWS_MAX_STEPS` (50), `FLOWS_FOREACH_MAX_ITEMS`
  (100), `FLOWS_STEP_OUTPUT_MAX_BYTES` (16384), `FLOWS_RUN_TIMEOUT_S`
  (300), `FLOWS_RUNS_PER_DAY` (200 per workspace); documented in
  `.env.example`.

## Branches
1. `feat/p14-flows-core` — D1–D8, tests (schema, templates, engine,
   permissions role × endpoint, workspace isolation, audit).
2. `feat/p14-flows-approval` — ADR-019: per-version approval, the
   allowlist, `deny_if_unattended(effect, subject=)`, `approval` and
   `llm` steps, budgets.
3. `feat/p14-flows-triggers` — schedule, loopback webhook (HMAC), internal
   events, retries/backoff, error flow, retention, notices bridge.
4. `feat/p14-flows-ui` — `/flows` pages and HUD line.
5. `feat/p14-flow-drafts` — the assistant drafts a definition as a
   proposal card.
6. `chore/p14-closeout` — preflight rows, e2e, runbook `flows.md`.

## Go/no-go
≥ 3 real flows run for two weeks; zero effects outside approved
allowlists in the audit; every write went through a card.

# Runbook — flows (Phase 14)

A flow is an owner-authored automation: a JSON definition of steps (read,
transform, foreach, notify, llm, approval) and one trigger (manual,
schedule, webhook). A version is immutable. It runs **unattended** (on its
schedule or webhook) only after the owner approved that exact version by
the sha256 and the allowlist hash shown on its review, and only inside that
allowlist (ADR-019). Every write goes through an approval card the owner
decides; a flow never sends, deletes or deploys on its own.

> **Phase 19 (ADR-023):** `make preflight` / `manage.py preflight` now
> calls only local and fake provider rows; every cloud provider row prints
> `WARN  provider:<name>  owner step: cloud call skipped` (never a go/no-go
> failure). A step below that needs a cloud row's PASS runs
> `make preflight-owner` (owner only, on a terminal: `FRIDAY_OWNER_PROBE=1`
> plus a typed `yes`).

Sources: `docs/adr/ADR-019-owner-approved-flows.md` (decisions 1–10),
`docs/prompts/phase-14-flows/brief.md` (D1–D10),
`docs/prompts/phase-14-flows/flows-draft.md` (the drafter's prompt).

## What runs where

| Piece | Where | What it may do |
|---|---|---|
| `/flows`, `/flows/<id>`, `/flows/runs/<id>` | the owner's browser (web channel, owner only) | write a definition or ask Friday for a draft, save drafts, review and approve a version, retire it, run by hand, turn a flow on/off, issue a webhook secret, cancel a run |
| `flows.draft` (purpose, tier `mid`) | one call per "Taslak yaz" | turns the owner's words into a draft shown in the editor; never saves; `FLOWS_DRAFTS_PER_DAY` (20) |
| `flows.tasks.execute_run` | worker | a manual run (attended, web channel) or an unattended run (flow channel, the approved allowlist only) |
| `flows.tasks.tick` | worker beat, every 60 s | fails runs stuck `running` or `queued` past twice `FLOWS_RUN_TIMEOUT_S` (`timeout`), resumes runs whose card was decided but whose resume was lost, then starts due schedules (a start more than 2 min late is skipped, never caught up) |
| `flows.tasks.prune` | worker beat, daily | deletes finished runs older than `FLOWS_RUN_RETENTION_DAYS` (30) and flows trashed more than `TRASH_RETENTION_DAYS` (30) ago |
| HUD `flows` line | `/hud` | counts of enabled flows, live, waiting and recently failed runs, the next start, the latest run's status and code; read-only |
| `POST /api/v1/flows/hooks/<id>` | the backend on this Mac only (Caddy exposes no hooks path) | starts the approved version of a webhook flow when the HMAC signature checks out |
| `flows.llm` (purpose, tier `cheap`) | inside a run | one call per `llm` step; personal-data (local) providers only; the `flows` budget |

## 1. First flow (owner step)

1. `/flows` → **Friday'e tarif et**: describe it in a sentence and press
   **Taslak yaz**, or write the JSON yourself under **Yeni akış**.
2. Fix any problem listed (path + reason), give it a name, **Taslak olarak
   kaydet**. The flow opens on its page as v1, a draft.
3. **Çalıştır** runs the latest draft by hand while you are there (web
   channel, like a chat turn). Check the run page: notifications, each
   step's output (scrubbed and size-capped), the error code if any. The
   scrubber keeps a value that is exactly one lowercase dashed UUID (a
   contact, flow or page id). Ids without dashes look like API keys and are
   redacted: in an `approval` step always write the dashed form, or the
   card ends `card_refused`.
4. **İncele ve onayla** on the draft: the list shows everything the flow
   may do unattended (read tools, approval cards it may open, the model
   call, notifications). A problem (`unpinned_scope`,
   `unpinned_destination`, `unknown_tool`, `not_unattended`) blocks
   approval: a scope or destination argument must be a literal, and a read
   tool must be opted into the `flow` channel. **Onayla** approves exactly
   what you saw; if anything changed meanwhile, the server answers with a
   conflict and you review again.

Editing creates a new draft; the approved version keeps running until you
approve the new one. **Emekliye ayır** stops an approved version for good.
**Kapat** stops every trigger without retiring anything; **Aç** resumes from
the next future occurrence (no catch-up).

## 2. Webhook trigger (owner step)

1. Set `FRIDAY_CREDENTIAL_KEY` in `.env` once (a Fernet key; back it up
   with the age key — losing it makes every stored secret unreadable):

   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Then `make up-local-tls` (or restart `web` and `worker`).
2. Approve a version whose trigger is `{"kind": "webhook"}`.
3. Flow page → **Webhook** → **Sır oluştur**. The secret is shown once;
   store it in the caller (for example a local n8n credential). A new
   secret invalidates the old one; **Sırrı kaldır** refuses every call.
4. The caller sends `POST http://127.0.0.1:8001/api/v1/flows/hooks/<flow id>`
   with a JSON object body (≤ 64 KB), `X-Friday-Timestamp: <unix seconds>`
   and `X-Friday-Signature: <hex HMAC-SHA256 of "<timestamp>.<raw body>">`.
   A timestamp older than 5 min, a replayed signature, an unknown flow or
   no secret all get the same `401`; more than 30 calls a minute get `429`.
   The body reaches the run only as untrusted `input`.

## 2b. Event trigger (Phase 20, ADR-024 decisions 2–3)

A version whose trigger is `{"kind": "event", "event": "<kind>",
"subject": "<id>" | "", "condition": "" | "<attr>=<value>"}` runs when that
thing happens inside Friday: `tasks.completed`, `approvals.decided`
(`decision=approved|rejected|expired`), `harness.implementation_finished`,
`nodes.came_online` or `flows.run_finished` (`status=…`; subject = the
watched flow). `GET /api/v1/flows/event-kinds?workspace=` lists the kinds,
their conditions and the subject candidates for the editor. Refusals at
save and approval: `unknown_event`, `bad_condition`, `subject_invalid`
(the subject is gone or in another workspace), `self_trigger` (a flow
cannot watch its own runs), `loop_shape` (a flow with an `approval` step
may watch `approvals.decided` only with `decision=approved` or
`decision=rejected`).

- A matching event only adds a row to the trigger queue; the tick starts
  the approved version within a minute (never inside another run). The run
  input is `{"event": {"kind", "subject", "attrs", "occurred_at", "depth"}}`
  — ids and closed tokens, never content — and is untrusted like any input.
- **Depth.** A run started by an event caused by another run is that run's
  depth + 1; a chain stops at `FLOWS_EVENT_MAX_DEPTH` (3): the fourth link
  is not queued and `flow.trigger_dropped` (`reason=depth`) is audited at
  most once per flow per hour. An owner action (a card decided on the web,
  a task completed by a person) restarts a chain at 0.
- A flow never fires on its own `flows.run_finished`, whatever its subject.
  An expired card that the same flow created is dropped `self_card`.
- **Caps.** `FLOWS_EVENT_RUNS_PER_HOUR` (20 per flow, `throttled`),
  `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` (50, `daily_cap`),
  `FLOWS_EVENT_FANOUT_MAX` (10 flows per event), `FLOWS_TRIGGER_QUEUE_MAX`
  (200 pending per workspace; more is skipped, `queue_full`),
  `FLOWS_TRIGGER_DRAIN_PER_TICK` (50), and `FLOWS_RUNS_PER_DAY` as for
  every run. Other drop codes: `flow_disabled`, `not_approved`,
  `trigger_changed` (the approved version no longer watches this). Every
  drop is audited `flow.trigger_dropped` (flow, kind, reason, depth).
- **Delivery.** Events from other apps are delivered **at most once** (the
  in-process dispatch after commit is lost if the process dies between the
  commit and the dispatch). `flows.run_finished` rows are written by the
  run's terminal write itself: exactly once. Processed queue rows are
  pruned after 7 days.

- **Residual loop (accepted, bounded).** Flow A with an `approval` step
  watching `flows.run_finished` of flow B, and flow B (no `approval` step)
  watching `approvals.decided` `decision=expired`, can loop through the beat
  sweep that expires A's cards: the sweep is a system emit, so each lap
  restarts at depth 0. It is bounded by the per-flow hourly (20) and daily
  (50) caps, the card TTL (one lap per expiry), `FLOWS_MAX_PENDING_CARDS`
  and your approval of both flows. If you see it, turn either flow off or
  give B a condition other than `decision=expired` (ADR-024, Consequences).
- Repeating drops (`throttled`, `daily_cap`, and for error rows
  `not_error_flow` and `flow_disabled`) are audited once per flow, code and
  hour (the rest are logged); a fan-out cut is audited `reason=fanout` once
  per workspace, kind and hour; a row whose start fails unexpectedly is
  dropped `internal` and the queue moves on.
- **The workspace's daily run cap.** A queued event or error row whose run
  would exceed `FLOWS_RUNS_PER_DAY` (200 runs per workspace per day, every
  trigger together) is dropped `throttled` too — the same code as the
  per-flow hourly cap. It is not retried: the event is gone. If you see
  `throttled` drops while a flow is far below 20 runs an hour, the
  workspace's daily cap is spent (read `flow.run_requested` in the audit
  log for what used it).

## 2c. Error flows and notices (Phase 20, ADR-024 decision 4)

- **Error flow.** A flow whose approved version has `{"kind": "error"}` runs
  only when another flow fails. On a flow's page pick it under **Hata
  akışı** (`PATCH /api/v1/flows/<id>` `{"error_flow": "<id>" | null}`): a
  live flow of the same workspace, not the flow itself
  (`error_flow_invalid`). A target not yet approved as an error flow is
  allowed with a warning; its failures are dropped `not_error_flow` until
  you approve an `error` version.
- **When it fires.** Only when an **unattended** run (schedule, webhook,
  event, poll) ends `failed`. Never for a manual run (you are watching), a
  cancelled run, or an error run's own failure (no recursion). Error starts
  share the hourly/daily per-flow caps and the queue cap, but not the
  depth cap: a failure at depth 3 still reaches its error flow (depth 4).
  If you change or clear a flow's error flow while a failure is still
  queued, the queued start is dropped `trigger_changed` (your newer choice
  wins).
- **Input.** `{"failed": {"flow_id", "flow_name", "run_id", "trigger",
  "error_code", "step_id", "finished_at"}}` — never the failed run's step
  outputs, input or messages. Treat it as untrusted like every input.
- **Notices.** With the heartbeat enabled on `/today` (`docs/runbooks/proactive.md`),
  each unattended run that left `notify` messages in the last 24 h becomes
  one notice "Akış: <flow name>" linking `/flows/runs/<id>`. The notice
  never contains the message text (it may come from a feed or a webhook):
  open the run to read it. Manual runs make no notice. An error flow with a
  `notify` step is how a failure reaches you.

## 2d. Poll trigger (Phase 20, ADR-024 decision 5)

- **Shape.** `{"kind": "poll", "tool": "<read>", "args": {…}, "every_minutes":
  5..1440}`. The tool must be a flow read that its connector declares
  pollable (`not_pollable` otherwise): today `feed_items` (keyed by the
  item's link), `hn_front_page` / `hn_search` (story id), `todoist_tasks`
  (task id) and `mail_search` (message id; metadata and snippet only);
  since Phase 21 also `github_issues` / `github_pull_requests` (issue/PR
  number; Friday-reduced titles and metadata, never a body — an item fires
  when it first appears in the newest-`perPage` window, an older item that
  slides in or one with no usable creation time is marked seen without
  firing; `docs/mcp/github.md`). `calendar_agenda` (no event id in its
  result) and the other GitHub reads are not pollable. Every argument is a literal (no
  `{{ }}` at all: `templates_not_allowed`) that the tool itself accepts
  (`invalid_arguments`); the tool appears on the approval screen like a
  `read` step's.
- **First poll = baseline.** After approval (and after turning the flow
  back on, or restoring and turning it on) the flow is due at once: the
  first poll records what is there now and starts **no run** — old items
  are never "new". A new approved version with other arguments baselines
  again. Later polls start **at most one run** per poll with only the new
  items as `input.items` (`input.count`, `input.tool`): at most
  `FLOWS_POLL_MAX_ITEMS` (20) and `FLOWS_POLL_INPUT_MAX_BYTES` (16 KB)
  after scrubbing; the rest come with the next poll. If the run cannot
  start (`throttled` by the daily cap, the flow turned off) nothing is
  marked seen, so the items come again.
- **Untrusted.** Items are connector data: they can make a run happen, never
  choose its effects. Use them in `notify` text (plain) or as an `llm`
  step's `data` (fenced); they can never fill a read's scope or a card's
  destination, and a notice never shows them.
- **What is stored.** `FlowPollState` keeps digests of item keys (at most
  `FLOWS_POLL_SEEN_MAX`, 1 000; the server refuses to boot if that is below
  ten times any pollable read's largest list), the last poll time, its
  closed outcome and the consecutive failures — never an item. The flow
  page shows the state; **Sıfırla** (`POST /api/v1/flows/<id>/poll/reset`)
  forgets it so the next poll (due at once) baselines again (audited
  `flow.poll_reset`). A first poll that fails stores nothing; until a
  baseline succeeds the page shows the last failure's code instead
  (`poll_failure` on `GET /api/v1/flows/<id>`). A reset pressed while a
  poll is reading waits for that poll to commit (§6).
- **Outcomes** (`flow.poll` in the audit log only when a run starts, the
  outcome changes or — Phase 21 — undated items were skipped, counted as
  `skipped_undated`): `baseline`, `no_new`, `started`, `poll_busy` (another
  poll of this flow was still running; it read nothing), `poll_truncated`
  (the result was cut because it was too long: lower the `limit` /
  `max_results` argument), `poll_shape` (the result had no structure at all
  — since Phase 21, formerly reported as `poll_truncated` — no list, or an
  item without its key), `poll_rate_limited` (Phase 21: the provider asked
  to wait — not a failure, see Rate), `read_refused`, `read_unavailable`, `read_failed`,
  `unattended_denied`, `not_pollable`, `allowlist_drift`, `not_approved`,
  `throttled`, `flow_disabled`, `trigger_changed`. Each poll's read is also
  its own `connector.read` row with request id `flowpoll:<flow id>`.
- **Rate.** At most every 5 minutes, plus the connector's own rate limit and
  cache. After `FLOWS_POLL_FAILURE_BACKOFF` (10) failed polls in a row the
  interval doubles each time, up to 24 h, until a poll succeeds; preflight
  warns from `FLOWS_POLL_FAILURE_WARN` (3). Since Phase 21 a read the
  provider rate-limited (GitHub's rate-limit text, an HTTP connector's 429)
  ends `poll_rate_limited` (also on a first poll, which then records an
  unbaselined state); Friday's own per-minute/per-hour connector limiter
  still ends `read_refused`. `poll_rate_limited` neither counts as a failure nor resets the
  count, and the next poll waits until `last_polled_at +
  FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` (60) — claimed once then, never
  every tick; preflight `flows_polls` warns with the next allowed time. A
  `read` step that meets a rate limit still ends `read_refused` and is
  never retried.
- **Isolation.** A poll runs in its own unattended context `flowpoll:<id>`
  that allows exactly that tool's read — no model call, no card, no other
  read or write (anything else is denied and recorded, source
  `flows.poll`). The run it starts is an ordinary unattended run of the
  approved version (trigger `poll`, depth 0); its failure fires the flow's
  error flow (§2c).

## 2e. Subflows (Phase 21, ADR-025 decisions 1–3)

- **Callee.** A flow is callable when its approved version has the
  trigger `{"kind": "subflow", "inputs": ["who", …], "output": "<step id>"}`:
  at most 10 input names (lowercase, not `input`), and `output` names a
  top-level step that is not an `approval` step (or is empty). Such a flow
  never runs on its own (no schedule, event, poll, webhook or manual
  start).
- **Caller.** A top-level step `{"id": "call", "kind": "subflow", "flow":
  "<flow id>", "input": {"who": "{{ steps.t.x }}"}}`. The flow id is a
  literal (`templates_not_allowed`, `subflow_invalid` for anything that is
  not a flow of this workspace); not inside a `foreach`
  (`subflow_in_loop`), never retried, at most `FLOWS_SUBFLOW_STEPS_MAX`
  (5) per flow. The editor's callee list is
  `GET /api/v1/flows/subflow-targets`. Approval needs the callee approved,
  on and callable (`subflow_not_callable`) and the input names to match
  its declared inputs (`subflow_input_mismatch`); an omitted input is
  `null`. Cycles (`subflow_cycle`) and chains deeper than
  `FLOWS_EVENT_MAX_DEPTH` (3, shared with event links: `subflow_too_deep`)
  are refused at save and at approval.
- **Review and pins.** The review shows each callee tree's effects. The
  approval pins each callee's approved version; re-approving a callee with
  a different definition, retiring or trashing it, or a changed read tool
  anywhere under it makes every caller refuse unattended runs
  (`allowlist_drift`) until re-approved, bottom-up. Re-approving a
  byte-identical callee is not drift. A callee turned off is not drift:
  the caller's step fails `subflow_unavailable`. The flow page shows
  `called_by` and a `subflow_warning` (`subflow_drift`,
  `subflow_unavailable`, `subflow_not_callable`).
- **Running.** The step starts a child run (trigger `subflow`, depth + 1,
  counted against the daily cap) in its own unattended context; the parent
  waits like on a card, then continues with `steps.<id>.output` =
  `{run_id, status, output, output_truncated}`. The output is untrusted
  data (never a card's destination) and at most
  `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` (8 KB; over it `output` is `null` and
  `output_truncated` true); the input at most
  `FLOWS_SUBFLOW_INPUT_MAX_BYTES` (8 KB, else `limit_exceeded`). A tree
  shares one executed-step, stored-output and retry-sleep budget, and the
  child's first segment gets only the parent's remaining time. A caller's
  approval approves nothing in the callee: a callee's `approval` steps
  make their own cards.
- **Errors and cancel.** A failed child fails the step `subflow_failed`
  (the deepest child's code in `subflow_error_code`), a cancelled one
  (also a rejected or expired card) cancels the parent `subflow_cancelled`.
  Only the root fires its error flow, once (`failed.subflow_error_code`);
  a child enqueues no `run_finished` or error rows. Cancelling a parent
  cancels its child and withdraws the child's card. A parent whose child
  never reports back is resumed by the tick (at most once per 5 min).

## 3. Limits and settings

`FLOWS_MAX_STEPS` 50, `FLOWS_FOREACH_MAX_ITEMS` 100,
`FLOWS_MAX_EXECUTED_STEPS` 500, `FLOWS_STEP_OUTPUT_MAX_BYTES` 16384,
`FLOWS_RUN_OUTPUT_MAX_BYTES` 262144, `FLOWS_RUN_TIMEOUT_S` 300,
`FLOWS_RUNS_PER_DAY` 200 (per workspace), `FLOWS_MAX_PENDING_CARDS` 5,
`FLOWS_DRAFTS_PER_DAY` 20, `AI_BUDGET_FLOWS_MONTHLY_USD` 3 /
`AI_BUDGET_FLOWS_DAILY_USD` 0.25 (the `flows` budget row is owner-editable
in the admin after the first migration); event triggers (§2b):
`FLOWS_EVENT_MAX_DEPTH` 3, `FLOWS_EVENT_FANOUT_MAX` 10,
`FLOWS_EVENT_RUNS_PER_HOUR` 20, `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` 50,
`FLOWS_TRIGGER_QUEUE_MAX` 200, `FLOWS_TRIGGER_DRAIN_PER_TICK` 50; poll
triggers (§2d): `FLOWS_POLL_MAX_ITEMS` 20, `FLOWS_POLL_INPUT_MAX_BYTES`
16384, `FLOWS_POLL_SEEN_MAX` 1000, `FLOWS_POLL_FAILURE_WARN` 3,
`FLOWS_POLL_FAILURE_BACKOFF` 10; subflows (§2e):
`FLOWS_SUBFLOW_STEPS_MAX` 5, `FLOWS_SUBFLOW_INPUT_MAX_BYTES` 8192,
`FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` 8192. All in `.env.example`.

## 4. Health — `manage.py preflight`

| Row | Fail / warn means | Fix |
|---|---|---|
| `flows_ai` | a purpose has no tier, budget or prompt | `uv run python manage.py seed_ai_defaults` |
| `flows_beat` | the tick or prune is not on the worker beat | check `config/celery.py`, restart `beat` |
| `flows_credential_key` | warn: no key and no stored secret (webhooks unavailable); fail: secrets stored but no key, a malformed key, or a stored secret the key cannot read (one log warning per unreadable secret) | set the key (the one that made the secrets, if you still have it); otherwise re-issue the listed flows' secrets |
| `flows_schedules` | a scheduled flow has no next run, or it is > 10 min overdue | is `beat` running? turning the flow off and on recomputes it |
| `flows_allowlists` | warn: the definition no longer matches its hash, or a tool changed since approval, so unattended runs refuse (`allowlist_drift`) | review and approve a new version |
| `flows_triggers` | fail: an approved event trigger names a kind that is no longer registered, or a subject that no longer exists; warn: queue rows pending > 5 min (tick behind), or drops in the last 24 h by reason | approve a new version with a live subject; is `beat` running?; read `flow.trigger_dropped` in the audit log |
| `flows_error_flows` | fail: the `flows.notified` probe is not registered (notices never arrive); warn: a flow's error flow is off, trashed or has no approved `error`-trigger version | approve an `{"kind": "error"}` version of the error flow, turn it on, or pick another |
| `flows_polls` | fail: an approved poll trigger's tool is no longer pollable, or `FLOWS_POLL_SEEN_MAX` is below ten times a pollable read's largest list; warn: a poll flow not polled within twice its interval (or never baselined), or failing `FLOWS_POLL_FAILURE_WARN` times in a row (with the outcome code) | approve a new version; is `beat` running?; read the flow page's poll state (`poll_truncated`: lower `limit`) |
| `flows_subflows` | fail: a caller's pin no longer resolves (a callee, or a tool under it, changed; names the root and the deepest drifted flow), its call tree is now a `loop_shape`, or the approved graph has a cycle or is too deep; warn: a callee turned off at any depth, or a waiting parent whose child ended > 5 min ago | re-approve bottom-up; turn the callee on; is `beat` running? |
| `flows_recent_runs` | warn: failures in the last 24 h by code, or runs queued/running past the timeout | open the run page; the tick fails stuck runs as `timeout` past twice the timeout |

Details carry purposes, closed codes, counts and flow id prefixes — never a
flow name, definition, input or output.

## 5. Error codes on a run

`read_refused`, `read_unavailable` (Phase 20: the read's source timed out
or could not be reached — `timeout`, `transport_error`,
`proxy_unavailable`; a step with a `retry` policy tries again),
`read_failed`, `template_error`, `limit_exceeded`,
`timeout`, `unattended_denied` (something outside the allowlist was tried
and refused — it is in the audit log), `llm_unavailable`,
`budget_exceeded`, `card_limit`, `card_refused`, `card_rejected`,
`card_expired`, `allowlist_drift`, `not_approved`, `flow_disabled`,
`internal`; subflows (§2e): `subflow_failed`, `subflow_cancelled`,
`subflow_unavailable`, `subflow_throttled`, `subflow_cycle`,
`subflow_too_deep`, `subflow_drift`. Queue drop codes (`flow.trigger_dropped`): `flow_disabled`,
`not_approved`, `trigger_changed`, `not_error_flow`, `self_card`,
`throttled`, `daily_cap`, `depth`, `queue_full`, `fanout`, `internal`. A
definition with `retry` on any step other than `read` or
`llm` is refused with `retry_not_allowed`.

**Step retries (Phase 20, ADR-024 decision 1).** A `read` or `llm` step may
carry `"retry": {"attempts": 2..3, "backoff_seconds": 1..30}` (`attempts`
counts the first try). Only `read_unavailable` and a transient
`llm_unavailable` (the gateway's own retryable failure, not a rate limit
and not a missing prompt) are retried; `read_refused` (including a
provider's `rate_limited`), `read_failed`, `budget_exceeded`, denials and
every `card_*` code fail at once, and an `approval` step or a card's
execution is never retried. Attempt *n* waits `backoff_seconds × 2^(n−2)`
±20 %, at most `FLOWS_RETRY_MAX_DELAY_S` (30) each and
`FLOWS_RETRY_MAX_TOTAL_S` (60) per run, never past the run's timeout; a
cancel during the wait ends the run `cancelled`. Every attempt is its own
step row (`FlowStepRun.attempt` 1, 2, 3), counts against
`FLOWS_MAX_EXECUTED_STEPS`, and — for `llm` — is its own gateway call with
its own `ModelUsage` row. `flow.run_finished` in the audit log carries
`retries` (how many retry attempts ran).

## 6. Known limits (v1)

Updated by the Phase 20 closeout (`chore/p20-closeout`) and the Phase 21
closeout (`chore/p21-closeout`); every Phase 20 owner step, setting,
preflight row and the go/no-go table are in
`docs/runbooks/flows-channels-v2-1.md`, Phase 21's (the PAT, the sidecar
rebuild, the pin check and its version-3 follow-up, subflows) in
`docs/runbooks/flows-subflows-github.md`.

- Unattended runs read only connectors opted into the `flow` channel
  (Phase 15 opted them in one by one; `/connectors` shows which); a
  `mail_read` and every write stay out of unattended runs.
- Subflows landed in Phase 21 (§2e): one child at a time, never inside a
  `foreach`, a literal callee, depth 3 shared with event links, and every
  approved change below a caller drifts it until re-approved bottom-up.
  Step retries (§5),
  internal-event triggers (§2b), error flows and the notices bridge (§2c)
  and poll triggers (§2d) landed in Phase 20. A poll run carries all of a
  poll's new items (never one run per item).
- Retries cover reads and `llm` steps only, inside one task (≤ 60 s of
  waits per run); a write, a card or an `approval` step is never retried.
- Event rows from other apps are delivered at most once (a crash between a
  commit and its dispatch loses the event); `flows.run_finished` and error
  rows exactly once; a queued start waits for the next tick (≤ 1 minute).
  Channel messages are not flow events.
- The cross-flow loop through the card sweep (§2b "Residual loop") is
  bounded by the caps, not refused.
- A poll holds its database transaction and its locks across the network
  read (at most `CONNECTOR_READ_TIMEOUT_SECONDS`): **Sıfırla** pressed
  while a poll is running waits until that poll commits, then forgets what
  it saw. A poll that fails before its first baseline stores no state; the
  flow page shows that failure's closed code (`poll_failure`, from the
  `flow.poll` audit row; the latest *new* failure code of the day). An item
  the read keeps returning stays in the seen set however many new items
  pass it (its digest moves to the newest end on every poll).
- Missed polls and schedules are never caught up. GitHub issues and pull
  requests are pollable since Phase 21 (new items only — never an edit,
  label, comment or close; titles and metadata, never a body; until the
  owner's version-3 pin commit both tools stay disabled). Calendar reads
  and GitHub CI runs are still not pollable.
- A worker that dies between a run's terminal write and its
  `flow.run_finished` audit row leaves the row missing; since the Phase 21
  closeout the tick records it (`"backfilled": true`) for runs that ended
  `succeeded` / `failed` 5 minutes to 1 day ago, at most 200 per tick. A
  run the stuck-run reaper ended `timeout` keeps that result even if its
  worker finishes later.
- Notices need the heartbeat on `/today` and never carry a notify text.
- Deleting a flow (**Sil** on its page) moves it to the trash (ADR-009): it
  stops at once (off, no next run, live runs cancelled, a waiting card
  withdrawn) and disappears from every list, trigger and webhook. **Geri
  yükle** on `/trash` brings it back turned off. A trashed flow is not
  part of a `purge_trash` request; the daily prune deletes it with its
  versions and runs `TRASH_RETENTION_DAYS` (30) after it was trashed.

# Runbook — flows and channels v2.1 (Phase 20)

Status: written with `chore/p20-closeout` (2026-12-11), after all six
Phase 20 branches merged into `integ/phase-13` (ADR-024, Proposed; becomes
Accepted on the owner's review). It gathers every owner step and limit of
the phase in one place; the details stay where they were written —
`docs/runbooks/flows.md` §2b–§2d and §5 (event, error and poll triggers,
retries) and `docs/runbooks/channels.md` (email sends, IMAP IDLE).

**Everything here that touches a real server is an owner step.** The
implementing agents made no real network call: every connector ran against
its fake server or an `httpx.MockTransport`, mail against the fake
IMAP/SMTP objects and a loopback IMAP server on 127.0.0.1, IMAP IDLE
responses are hand-written RFC 2177 / RFC 9051 fixtures. Live confirmation
against your mail server and your feeds is yours (§2.7, §6). Agents and CI
run `make preflight` / `--no-model-calls` only.

Sources: `docs/prompts/phase-20-flows-channels-v21/brief.md` (D1–D9),
`docs/adr/ADR-024-flow-triggers-v2-retries-email-sends.md` (decisions 1–7
and their "As landed" notes, "Closeout").

Contents: 1 what changed · 2 owner steps · 3 settings · 4 limits ·
5 preflight rows · 6 go/no-go · 7 residual risks · 8 test evidence.

## 1. What changed (one paragraph per branch)

- **Step retries** (`feat/p20-step-retries`, merge `ff354c89`). A `read`
  or `llm` step may carry `"retry": {"attempts": 2..3, "backoff_seconds":
  1..30}`. Only a transient read (`read_unavailable`: timeout, transport
  error, proxy unavailable) and a transient gateway failure
  (`llm_unavailable`, not a rate limit, not a missing prompt) are retried.
  A read that used to end `read_refused` for a network blip now ends
  `read_unavailable` — the code changed even without a `retry` policy.
  No write, card or approval step is ever retried.
- **Email sends** (`feat/p20-email-send`, `d0b9cd8a`). `channel_send`
  reaches a paired **email** contact: a new message (`Auto-Submitted:
  auto-generated`) to the paired address only, with an optional one-line
  subject shown on the card; capped per contact and per email account.
- **Event triggers** (`feat/p20-event-triggers`, `a79da318`). A flow can
  start when a task is completed, a card is decided, a harness
  implementation finishes, a node comes online or another flow finishes;
  chains stop at depth 3. The tick starts queued runs within a minute.
- **IMAP IDLE** (`feat/p20-imap-idle`, `2b91604f`). An email account whose
  server offers IDLE keeps one session and fetches new mail within seconds;
  without IDLE, or after repeated early failures, it polls every 2 minutes
  as before. Setting `idle: auto | off` on `/integrations`.
- **Error flows and notices** (`feat/p20-error-flows`, `7a22da39`). A
  failed unattended run starts the flow's chosen error flow; every
  unattended run that left `notify` messages becomes one heartbeat notice
  "Akış: <flow name>" (never the message text).
- **Poll triggers** (`feat/p20-poll-triggers`, `adb52877`). A flow can
  start when a pollable read (`feed_items`, `hn_front_page`, `hn_search`,
  `todoist_tasks`, `mail_search`) shows new items: the first poll baselines,
  later polls start at most one run with only the new items.
- **Closeout** (`chore/p20-closeout`). The cross-app e2e (§8); the branch-4
  review minors: an item the read keeps returning is never evicted from the
  seen set (so it never fires twice), only a real lock conflict is
  `poll_busy`, the flow list reads poll states in one query, and a poll
  flow that never baselined shows its last failure code on its page
  (`poll_failure`); this runbook.

## 2. Owner steps

Do them in this order; each is optional except where noted.

### 2.1 Enable the heartbeat (needed for every notice)
Notices from flows reach you only through the heartbeat. On `/today` enable
the **heartbeat** (interval 15/30/60/120 min; `docs/runbooks/proactive.md`).
Its first run records a baseline and notifies nothing. From then on each
unattended run that left `notify` messages in the last 24 h becomes one
notice "Akış: <flow name>" linking `/flows/runs/<id>`; open the run to read
the message. Manual runs never make a notice.

### 2.2 Add retries to flaky steps
For a read of a source that blips (a feed host, a slow API) or an `llm`
step, add `"retry": {"attempts": 2, "backoff_seconds": 5}` to the step and
approve the new version (the retry policy is part of the approved sha256;
the allowlist does not change). Caps: `FLOWS_RETRY_MAX_DELAY_S` (30 s per
wait), `FLOWS_RETRY_MAX_TOTAL_S` (60 s per run), never past the run's
timeout. The run page shows every attempt as its own row; each `llm`
attempt is its own `ModelUsage` row under the `flows` budget.

### 2.3 Event triggers
Pick the event on the flow editor (`GET /api/v1/flows/event-kinds` lists
kinds, conditions and subjects). Rules that refuse at save/approval:
`self_trigger` (a flow cannot watch its own runs), `loop_shape` (a flow
with an `approval` step may watch `approvals.decided` only with
`decision=approved` or `decision=rejected`). **Avoid the residual loop**
(§7): never pair a card-making flow A that watches flow B with a flow B
that watches `approvals.decided` `decision=expired`.

### 2.4 Set error flows
1. Create a flow with trigger `{"kind": "error"}` and a `notify` step, e.g.
   `"Akış hatası: {{ input.failed.error_code }}"`; approve it and turn it on.
2. On each unattended flow's page choose it under **Hata akışı** (`PATCH
   /api/v1/flows/<id>` `{"error_flow": "<id>"}`). A warning on the page
   (`not_error_flow`, `error_flow_disabled`) means it would not run today.
3. With the heartbeat on (§2.1), a failure reaches you as one notice.
   The error run's input is ids and closed codes only
   (`input.failed.flow_id`, `flow_name`, `run_id`, `trigger`, `error_code`,
   `step_id`, `finished_at`), never the failed run's data.

### 2.5 Pick poll sources and intervals
1. Bind the connector (`/connectors`) and, for feeds, add the feed.
2. Create a flow with `{"kind": "poll", "tool": "feed_items", "args":
   {"feed": "<name>", "limit": 20}, "every_minutes": 15}` (5–1440; every
   argument a literal). Approve it: the first poll runs on the next tick and
   **only records a baseline** — no run for items already there.
3. Choose the interval by how fast you need to hear and the source's rate
   limit: feeds 15–60 min, Hacker News 15–30, Todoist 5–15, mail search
   10–30. A run carries at most `FLOWS_POLL_MAX_ITEMS` (20) items; the rest
   come next poll.
4. The flow page shows the poll state (last poll, outcome, failures) — or,
   before the first baseline, the last failure code. `poll_truncated`:
   lower the `limit` argument. **Sıfırla** forgets the seen items; the next
   poll baselines again (no run).

### 2.6 Enable an email contact for sends
1. Email must already work (`docs/runbooks/channels.md` → Email: app
   password, settings, enabled account).
2. Pair the contact's address on `/integrations` (owner-initiated code).
3. Friday proposes a mail through the web chat ("… e-posta ile yaz: …") or
   a flow's `approval` step `{"tool": "channel_send", "args": {"peer":
   "<peer UUID>", "text": "…", "subject": "…"}}` (the peer is a literal).
4. Approve the card on `/approvals` after reading the subject and the whole
   text. It is sent once, never retried; it is **not** saved to your Sent
   folder (the card and the `channel.send` audit row are the record). Caps:
   `CHANNEL_SEND_PER_PEER_PER_DAY` (20) per contact and
   `CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY` (10) per email account.
5. **Live check (owner):** send one mail to an address you own and confirm
   in that inbox: one recipient, your subject, `Auto-Submitted:
   auto-generated`, no `In-Reply-To`.

### 2.7 Check IMAP IDLE against your real server
1. The email account's **IDLE** select on `/integrations` is `auto` by
   default (`off` keeps the 2-minute poll).
2. Restart the `channels` service, wait a minute and run `make preflight`:
   `channels_email_idle` should read `email@…=idle`. `server has no IDLE,
   polling` is a PASS (re-tried after 24 h); a WARN `IDLE fallback active`
   with a code means three sessions failed before IDLE was confirmed and the
   account polls for up to 1 h (`idle_refused`, `server_bye`,
   `line_too_long`, `unexpected_response`, `timeout`, `closed`, or a
   connection code).
3. **Live check (owner):** from a paired address, send Friday a mail and
   time the reply — within a minute with IDLE (the poll path takes up to
   2 minutes plus the turn). `channels_poll` stays PASS while a quiet IDLE
   session keeps stamping `last_ok_at`.

## 3. Settings (all in both `.env.example` files, safe defaults)

| Setting | Default | What it bounds |
|---|---|---|
| `FLOWS_RETRY_MAX_DELAY_S` | 30 | one retry wait |
| `FLOWS_RETRY_MAX_TOTAL_S` | 60 | all retry waits of one run |
| `FLOWS_EVENT_MAX_DEPTH` | 3 | event chain depth (ADR-019 decision 6) |
| `FLOWS_EVENT_FANOUT_MAX` | 10 | flows started by one event |
| `FLOWS_EVENT_RUNS_PER_HOUR` | 20 | event/error runs per flow per hour (`throttled`) |
| `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` | 50 | event/error runs per flow per day (`daily_cap`) |
| `FLOWS_TRIGGER_QUEUE_MAX` | 200 | pending queue rows per workspace (`queue_full`) |
| `FLOWS_TRIGGER_DRAIN_PER_TICK` | 50 | queue rows started per tick |
| `FLOWS_POLL_MAX_ITEMS` | 20 | new items per poll run |
| `FLOWS_POLL_INPUT_MAX_BYTES` | 16384 | a poll run's items after scrubbing |
| `FLOWS_POLL_SEEN_MAX` | 1000 | seen digests per poll flow (≥ 10 × the largest pollable list, else the server refuses to boot: `flows.E001`) |
| `FLOWS_POLL_FAILURE_WARN` | 3 | consecutive failed polls before preflight WARNs |
| `FLOWS_POLL_FAILURE_BACKOFF` | 10 | consecutive failed polls before the interval doubles (up to 24 h) |
| `CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY` | 10 | started emails per email account per 24 h |

`FLOWS_RUNS_PER_DAY` (200 per workspace) still bounds every run of every
trigger together. IDLE has no setting beyond the account's `idle`: the read
tick is 30 s, a fetch runs at least every 10 minutes (so IDLE is effectively
re-armed every 10 minutes, below RFC 2177's 29), a server without IDLE is
re-tried after 24 h, three early failures fall back to polling for 1 h.

## 4. Limits (what this phase does not do)

- **Subflows** are not built (ADR-019 decision 6; ADR-024 decision 7).
- **No write is ever retried**; a retry wait runs inside the task (≤ 60 s
  per run), never across tasks.
- **Event delivery** from other apps is **at most once** (a process dying
  between a commit and its in-process dispatch loses the event);
  `flows.run_finished` and error rows are exactly once. Latency ≤ 1 minute
  (the tick). Channel messages are not flow events.
- **Polls**: one run per poll (never one per item); no catch-up of missed
  polls; GitHub and calendar reads are not pollable; a poll **holds its
  transaction and its locks across the network read** (at most the
  connector's read timeout, `CONNECTOR_READ_TIMEOUT_SECONDS`, 10 s): a
  **Sıfırla** pressed during a poll waits until that poll commits, then
  forgets what it saw. A poll that fails before its first baseline stores
  no state; the flow page shows its code from the audit (`poll_failure`,
  the latest new failure code that day).
- **Notices** need the heartbeat (§2.1) and never carry a notify text.
- **Email sends**: text only, no attachments, no HTML, not saved to Sent,
  one recipient (the paired address); a reply to a thread Friday did not
  receive is not possible.
- **IDLE**: one folder per account (the configured one); multi-folder IDLE
  is deferred; a server that never pushes `EXISTS` is caught by the
  10-minute safety fetch.
- Deferred (brief "Deferred"): the OAuth2 helper, new keyed connectors,
  WhatsApp, Workshop, group chats, attachments, owner-set flow variables,
  channel event kinds, provider webhooks (need a public listener).

## 5. Preflight rows added in this phase

All read-only; none makes a network call (the IDLE row reads state only).

| Row | PASS | WARN / FAIL |
|---|---|---|
| `flows_triggers` | event-triggered flows watching live kinds and subjects; queue drained, no drops | FAIL: an approved event trigger names an unregistered kind or a gone subject; WARN: rows pending > 5 min (tick behind), drops in the last 24 h by reason |
| `flows_error_flows` | every chosen error flow is live, on and approved with `{"kind": "error"}`; `flows.notified` registered | FAIL: the probe is not registered (no notice would arrive); WARN per flow (id prefix, `not_error_flow` / `error_flow_disabled`) |
| `flows_polls` | every poll flow polled within twice its interval | FAIL: an approved poll tool is no longer pollable, or `FLOWS_POLL_SEEN_MAX` < 10 × a pollable list; WARN: late or never baselined, or failing `FLOWS_POLL_FAILURE_WARN` times in a row (with the code) |
| `flows_allowlists` (extended) | the poll trigger's read is covered like a step's | WARN `allowlist_drift` |
| `channels_email_idle` | each enabled email account `idle`, or polled by choice (`idle off`) or because the server has no IDLE | WARN: IDLE fallback active (with `last_error`) |

Fixes: `docs/runbooks/flows.md` §4, `docs/runbooks/channels.md` → Preflight
rows.

## 6. Go / no-go (owner)

Over **two weeks** on your install, with the heartbeat enabled:

1. At least one poll flow, one event-triggered flow and one error flow each
   ran unattended from an approved version.
2. Zero effects outside approved allowlists: every `connector.read` audit
   row whose request id starts `flowrun:` or `flowpoll:` names a tool in
   that flow's approved allowlist; no unexpected
   `proactive.unattended_denied`.
3. Zero `flow.trigger_dropped` with `reason=depth` you did not expect.
4. Zero retried writes: no step row of an `approval` step with `attempt >
   1` (structural), and no card with two `channel.send` rows in the audit.
5. At least one email started through an approved `channel_send` card
   delivered to a paired address (§2.6 step 5).
6. On an IDLE-capable server: a mail from a paired address answered within
   a minute of arrival, and `channels_email_idle` PASS (`=idle`) in `make
   preflight`.

| Period | Poll / event / error runs (counts) | Out-of-allowlist effects | Unexpected depth drops | Retried writes | Email sent via card | IDLE reply time + `channels_email_idle` | Result |
|---|---|---|---|---|---|---|---|
| | | | | | | | |

Enabling the heartbeat, pairing an email contact and every live server
check remain your steps.

## 7. Residual risks (ADR-024, Consequences)

- **Cross-flow loop through the card sweep.** Flow A has an `approval` step
  and watches `flows.run_finished` of flow B; flow B has no `approval` step
  and watches `approvals.decided` `decision=expired`. A's card expires in
  the beat sweep (a system emit, depth 0), which starts B; B finishing
  starts A at depth 1, which makes a new card, and so on: each lap restarts
  at depth 0, so the depth cap does not stop it, and neither flow is
  refused (`loop_shape` and `self_card` see one flow at a time). Bounded by
  `FLOWS_EVENT_RUNS_PER_HOUR` (20) and `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW`
  (50) per flow, one lap per card TTL, `FLOWS_MAX_PENDING_CARDS` and your
  approval of both versions; every lap's card is on `/approvals`. If you
  see it, turn either flow off or give B another condition. Carrying the
  originating run's depth onto a sweep expiry of a flow-made card would
  close it (a later change).
- **Untrusted data steers *when*, never *what*.** A feed item, a matched
  mail or another flow's event can make an approved flow run (bounded as
  above) and change the text an `llm` step sees (fenced) or a card proposes
  (you read the whole text before deciding). It cannot add a tool, widen
  an argument, choose a recipient, decide a card or reach another
  workspace.
- **At-most-once events** (§4): a crash between a commit and the dispatch
  loses that event's trigger.
- **A poll holds a database connection** for the length of its read (§4).
- **IDLE latency, not trust.** Inbound mail is screened, deduplicated and
  fenced exactly as on the poll path; a server that never sends `EXISTS`
  is caught by the 10-minute safety fetch.
- **Started mail is not in your Sent folder**; the card and the audit row
  are the record.
- **Poll digests reveal nothing about items**, but each `flow.poll` audit
  row carries the item count of the run it started.
- **Retries cost.** An `llm` retry is a second billed call (each its own
  `ModelUsage` row, within the `flows` budget).

## 8. Test evidence (CI, no network)

- `backend/ops/tests/test_flows_channels_v21_e2e.py`: a transient feed read
  retried then succeeding; a poll baseline then one run with only the new
  feed item, its `llm` step retrying once, one `flows.notified` key
  without the notify text, preflight `flows_polls` PASS; a chain of four
  flows stopping at depth 3 with one `flow.trigger_dropped`; a failed event
  run firing its error flow and one heartbeat notice without the notify
  text; an approval step's email `channel_send` card approved on the web
  and sent once to the paired address; IMAP IDLE on a loopback server
  receiving `* 5 EXISTS` and the mail entering the pipeline as a fenced,
  untrusted turn (`channels_email_idle` PASS).
- Per branch: `flows/tests/test_retries.py`, `test_event_triggers.py`,
  `test_error_flows.py`, `test_poll_triggers.py`;
  `channels/tests/test_email_send.py`, `test_email_idle.py` (TLS and plain
  TCP on 127.0.0.1); `ops/tests/test_flows_error_flows.py`,
  `test_preflight_flows.py`, `test_preflight_channels.py`.

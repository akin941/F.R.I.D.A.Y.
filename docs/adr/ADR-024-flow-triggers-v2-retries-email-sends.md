# ADR-024: Flow Triggers v2, Step Retries and Email Sends

## Status
Proposed 2026-12-11 — written with the Phase 20 brief
(`docs/prompts/phase-20-flows-channels-v21/brief.md`) and committed with it
on `docs/p20-brief`; revised the same day after the brief's independent
review (REVISE). Each implementing branch adds an "As landed" note to the
decision it implements. Becomes Accepted on the owner's review after the Phase 20
closeout. **Amends ADR-019** decisions 5 and 6, **ADR-022** decision 4 and
**ADR-020** decisions 4 and 6. Builds on ADR-001, ADR-003, ADR-004,
ADR-009, ADR-010, ADR-016 and ADR-021.
Amended 2026-12-11 by the closeout (`chore/p20-closeout`): every decision
has landed (decision 7 stays a deferral); the e2e, the owner runbook
(`docs/runbooks/flows-channels-v2-1.md`) and the branch-4 review follow-ups
are recorded in "Closeout". Still **Proposed**: becomes Accepted on the
owner's review (the two-week go/no-go in the runbook is the owner's).

## Context
Phases 14–16 deferred the automation pieces n8n users reach for first:
retrying a flaky step, starting a flow when something happens inside Friday
or appears in a connector, an error flow, and starting an email (rather than
only replying to one). ADR-019 sketched the rules for some of them ("event
triggers carry a depth counter (≤ 3)", "the error flow has its own approved
version and allowlist and receives the failure as untrusted input") without
a mechanism; ADR-020 refused email sends and IMAP IDLE. Each needs a small
widening of when Friday acts unattended, so they are decided together under
one threat model: **untrusted data may steer *when* an approved flow runs and
*what text* it carries, never *which* effects it has.**

## Decision
1. **Retries are for reads and model calls only.** A step may declare
   `retry: {attempts: 2..3, backoff_seconds: 1..30}` only when it is a
   `read` or an `llm` step; it is part of the definition and therefore of
   the approved sha256. A read is retried only on closed transient codes
   (`timeout`, `transport_error`, `proxy_unavailable`), an `llm` step only
   on `llm_unavailable`; refusals, denials, rate limits, budgets and every
   card code are never retried. **No write is ever retried automatically:**
   an `approval` step, a card's execution and a `channel_send` delivery stay
   at-most-once (ADR-004, ADR-020 decision 4). Backoff is exponential with
   jitter, capped per attempt (30 s) and per run (60 s) and by the run's
   wall time; every attempt is its own step row, counts against the
   executed-step budget, and — for `llm` — is its own gateway call with its
   own `ModelUsage` row under the `flows.llm` budget.

   *As landed (`feat/p20-step-retries`):* `flows.schema` accepts `retry`
   (both keys required, integers) on `read`/`llm` and refuses it elsewhere
   as `retry_not_allowed`; the allowlist is unchanged. `step_read` keeps
   the read's code — `RETRYABLE_READ_CODES` end as `read_unavailable`
   (retryable), every other `ReadToolError` stays `read_refused`, any other
   exception `read_failed`. `step_llm` marks `llm_unavailable` retryable
   only when the gateway's `GatewayError.retryable` is set and its
   `error_type` is not `rate_limit` (so an auth error, a pool cooling after
   429s, or a missing `friday_flows_llm` prompt fail once); `BudgetExceeded`
   stays `budget_exceeded`. `Engine.run_step` is the only retry loop and
   reads a policy only for `RETRY_STEP_KINDS = {read, llm}`; a structural
   test pins that only `step_read` and `step_llm` raise a retryable
   `StepFailed`. Backoff sleeps through the engine's injectable
   `_sleep`/`_monotonic`/`_jitter` in ≤ 5 s slices with a cancel check per
   slice; `FLOWS_RETRY_MAX_DELAY_S` (30) and `FLOWS_RETRY_MAX_TOTAL_S` (60)
   are settings. Each attempt is a `FlowStepRun` row with `attempt` 1..3
   (no migration: the column existed); `flow.run_finished` carries
   `retries` = rows with `attempt > 1`.
2. **Event triggers (amends ADR-019 decision 6).** A version may name one
   registered `core.events` kind, an optional subject (validated by the
   owning app's callback at creation and approval; a flow never watches its
   own `flows.run_finished`) and an optional closed condition. Matching
   events enqueue a row; the existing flows tick starts the run from the
   approved version **outside any unattended context**, so
   `start_unattended_run`'s "a run cannot start a run" guard is unchanged.
   **Depth:** every run records `trigger_depth`; a row enqueued by a flow
   run's terminal write, or by an event emitted while a flow run executes,
   is that run's depth + 1; a row past depth 3 is not enqueued and the drop
   is audited. A flow never matches its own `flows.run_finished`, whatever
   its subject. A chain that passes through an **owner** action (a card
   approved or rejected on the web, a task completed by a person) restarts
   at 0 — the owner is the brake there. **System-driven** emits (the beat
   that expires cards, `actor=None` revokes, harness worker transitions,
   node hellos) are not braked by anyone, so they are bounded instead: a
   flow with an `approval` step may not watch `approvals.decided` except
   `decision=approved`/`rejected` (refused at creation and approval as a
   loop shape), an expired row about a card the same flow created is
   dropped at drain, and event runs are capped per flow per hour and per
   day. Event input is ids and closed tokens only and counts as derived
   data for pinning.

   *As landed (`feat/p20-event-triggers`):* the trigger is
   `{"kind": "event", "event", "subject", "condition"}`; the watchable kinds
   are `tasks.completed`, `approvals.decided`,
   `harness.implementation_finished`, `nodes.came_online` and
   `flows.run_finished` (`flows.triggers.TRIGGER_EVENT_KINDS`). Shape,
   registered kind and closed condition are checked by the schema
   (`unknown_event`, `bad_condition`, `unknown_keys`); the subject
   (`subject_invalid`, through the owning app's `for_actor()` callback),
   `self_trigger` and `loop_shape` by `triggers.event_trigger_problems` at
   `create_version` and again at approval (`preview_version(actor=...)`).
   `Flow` gains `trigger_kind`, `trigger_event`, `trigger_subject`,
   `trigger_condition` (indexes `(trigger_kind, enabled, next_run_at)` and
   `(workspace, trigger_event)`; a data migration fills them), written only
   by `triggers.sync_trigger` from the approve, retire, enable/disable,
   trash and restore paths; the schedule claim advances `next_run_at` of
   `trigger_kind="schedule"` rows only (a structural test pins the writers).
   `FlowRun.trigger_depth` comes from the queue row and `flow.run_requested`
   carries `depth`. `FlowStepRun.request_id` (indexed) is written by the
   approval step -- also for a card withdrawn because the run was cancelled
   while making it -- and the drain's `self_card` drop is
   `FlowStepRun.objects.filter(request_id=..., run__flow_id=...).exists()`.
   The drain (in `flows.tasks.tick`, after the schedules) drops with
   `flow_disabled`, `not_approved`, `trigger_changed`, `self_card`,
   `throttled` (hourly per flow, or the workspace's daily run cap) and
   `daily_cap`; every drop is audited `flow.trigger_dropped` (flow, kind,
   reason, depth). Settings `FLOWS_EVENT_MAX_DEPTH` 3,
   `FLOWS_EVENT_FANOUT_MAX` 10, `FLOWS_EVENT_RUNS_PER_HOUR` 20,
   `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` 50, `FLOWS_TRIGGER_QUEUE_MAX` 200 (an
   over-cap insert is skipped, `queue_full`, audited once per workspace per
   day), `FLOWS_TRIGGER_DRAIN_PER_TICK` 50. `GET /api/v1/flows/event-kinds`
   (owner, web) lists kinds, conditions, subjects and the loop-shape
   conditions for the editor; preflight row `flows_triggers`. Error rows
   are branch 3's.
3. **The flows subscriber may insert (amends ADR-022 decision 4).** The
   flows trigger subscriber is the one `core.events` handler allowed, in its
   isolated, time-bounded dispatch, **one indexed SELECT** of matching flows
   (bounded fan-out) and **one bulk INSERT** of queue rows (ignoring
   conflicts on a unique `(flow, source key)`); the depth comes from a
   flows-owned context variable set while a run executes, **captured at
   emit time** through a new `core.events` emit-context hook (closed tokens
   on the immutable event), never read at the later on-commit dispatch and
   never from a query. It still starts nothing, dispatches nothing, calls no model and
   touches no guarded service. Its rows are delivered **at most once** (an
   in-process on-commit dispatch is lost if the process dies in between).
   `flows.run_finished` and error rows are enqueued in-process by the
   terminal write itself (same transaction): **exactly once**, with an exact
   depth. The queue is workspace-scoped (`for_actor()`), and the tick claims
   rows with `skip_locked`, so a row starts at most one run.

   *As landed (`feat/p20-event-triggers`):* `core.events` gains
   `register_emit_context(provider)` and `Event.context` (a read-only
   mapping, default empty); `emit` calls `capture_context()` at emit time
   (keys are tokens, values `[a-z0-9_]{1,32}`, a duplicate key or a
   non-mapping raises `EventInvalid` at the emit site); the module still
   imports only the standard library and `django.db.transaction`. `flows`
   registers `triggers.emit_context` (`{"flows_depth": "<n>"}` while
   `triggers.current_run_depth` is set -- by `engine._execute` around the
   whole execution of every run) and subscribes `triggers.on_event` to the
   four non-flows kinds. `on_event` is one SELECT (matching on workspace,
   kind, subject `""` or equal, condition in SQL; the workspace's pending
   count as a subquery; `FLOWS_EVENT_FANOUT_MAX` rows) and one
   `bulk_create(ignore_conflicts=True)` (`source_key` `event:<Event.id>`),
   pinned by `django_assert_num_queries(2)`; a depth drop adds one
   throttled audit row. The five terminal sites call
   `triggers.run_terminal(run_id, status)`, which emits
   `flows.run_finished` and calls `enqueue_for_terminal` (`run:<run id>`,
   source flow excluded, depth = source + 1) in the same transaction. The
   drain claims one row per transaction with `select_for_update(
   skip_locked=True)` and calls `start_unattended_run(..., trigger_depth=)`
   in it (outside any context). Processed rows are pruned after 7 days by
   `flows.tasks.prune`.
4. **Error flows (concretes ADR-019 decision 6).** The owner names, over
   the web, an error flow in the same workspace; it runs only from an
   approved version whose trigger is `error`, through the same queue, when
   an **unattended** run of the watched flow ends `failed`. An error run's
   own failure never fires an error flow; a manual or cancelled run fires
   nothing. Error rows are exempt from the depth cap (they cannot chain), so
   a failure at depth 3 still reaches its error flow. The input is Friday-generated (ids, the owner's flow name,
   closed codes) and never carries step outputs, input or messages; it is
   still treated as derived. A notice probe tells the owner that an
   unattended run left messages, by flow name and link only — **a notice
   never carries a `notify` text**, which may come from untrusted data.

   *As landed (`feat/p20-error-flows`):* the trigger is `{"kind": "error"}`
   (no other key; `FlowRun.TriggerKind.ERROR`, `FlowTriggerQueue.Kind.ERROR`).
   `Flow.error_flow` (nullable self-FK, `SET_NULL`) is set only through
   `PATCH /api/v1/flows/<id>` `{"error_flow": <uuid> | null}` (owner, web,
   `deny_if_unattended`; audited `flow.updated` with the field name only):
   the target is a live flow of the same workspace reached through
   `for_actor()`, never the flow itself, else `error_flow_invalid`. The flow
   payload carries `error_flow` and `error_flow_warning` (`not_error_flow`,
   `error_flow_disabled`, or ""); the flow page has a "Hata akışı" select.
   `triggers.enqueue_for_terminal` (inside every terminal write) adds one
   row `error:<run id>` when the run ended `failed` and its trigger is in
   `ERROR_SOURCE_TRIGGERS` (`schedule`, `webhook`, `event`, `poll`) --
   never `manual`, never `error` -- at the source's depth + 1, exempt from
   the depth cap but not from `FLOWS_TRIGGER_QUEUE_MAX`. The input is
   `{"failed": {"flow_id", "flow_name" (scrubbed, <= 80), "run_id",
   "trigger", "error_code", "step_id" (the last failed step row's id),
   "finished_at"}}`. The drain drops `not_error_flow` when the target's
   approved version is not `error`; error runs share the per-flow hourly
   and daily caps, counted over error runs; `start_unattended_run` accepts
   depth `FLOWS_EVENT_MAX_DEPTH + 1` for an error run only, so a depth-3
   failure reaches its error flow (depth 4) and that run's own
   `flows.run_finished` rows are dropped `depth`. The notices bridge is
   `flows.probes` (`flows.notified`): unattended terminal runs of live flows
   finished in the last 24 h with non-empty `messages`, keyed by run id,
   labelled `Akış: <flow name>` through `probes.safe_label`, linking
   `/flows/runs/<id>`; `messages` is never read. `core.probes` gains the
   `flows` digest section and the `/flows`, `/flows/runs/<id>` links. The
   run page shows the trigger, the chain depth and each step's attempt.
   Preflight `flows_error_flows`: FAIL when the probe is not registered,
   WARN per flow whose error flow would not run (id prefixes and codes).
   Also landed here, from branch 2's review: drain cap drops (`throttled`,
   `daily_cap`) are audited once per flow, code and hour and logged
   otherwise; a row whose processing raises anything is rolled back to its
   savepoint and dropped `internal` (audited; the log names the exception
   type only), so the queue never stalls; `depth` from
   `start_unattended_run` keeps its code; the fan-out cap fetches one row
   more and, when it cuts, audits `flow.trigger_dropped` `reason=fanout`
   once per workspace, kind and hour.
5. **Poll triggers are a second kind of unattended context (amends ADR-019
   decision 5).** Which reads may be polled, and which field identifies an
   item, is declared by reviewed connector code (`poll_items`, part of the
   tool's fingerprint only when set), never by the owner. The trigger's
   tool and literal arguments are part of the approved definition and its
   allowlist. A poll runs in a Celery task that re-verifies the approved
   version, then opens `unattended_run("flowpoll:<flow id>")` whose
   `allowed_effects` are exactly that tool's `read_tool` and
   `connector_read` pairs and whose `allowed_purposes` are empty; every
   other effect is denied and recorded. The first poll (and any change of
   tool or arguments) only baselines; later polls start at most one run
   with at most 20 new, scrubbed, bounded items as `input.items` (derived
   data), recording item **digests** only, in a workspace-scoped state row
   locked per poll (a concurrent poll of the same flow reads nothing). A
   refused start marks nothing seen; a failed first poll stores nothing.
   The seen set holds at least ten times the largest list the tool can
   return. Poll flows share the schedule cursor column but are claimed
   only by a poll-aware claim.

   *As landed (`feat/p20-poll-triggers`, 2026-12-11):* `tools.registry`
   defines `PollItems(list_path, key, max_items, limit_arg)` and
   `ReadToolSpec.poll_items` (registration refuses it off a sync `flow`
   read or with a bad shape); `connectors.manifest.ToolPolicy.poll_items`
   is the same object, allowed only on a `flow_read` sync read, with
   `max_items` equal to the serializer's `limit_arg` maximum, and
   `register_reads` copies it. First opt-ins: `feed_items` (key `link`:
   the projection carries no entry id; an item whose unsafe link was
   dropped to "" is skipped), `hn_front_page` / `hn_search` (`id`, 30),
   `todoist_tasks` (`id`, 50), `mail_search` (`id`, 20). Left out:
   `calendar_agenda` (no event id in its projection) and `github_ci_status`
   (the MCP server answers JSON-in-text, no reduced structure). The trigger
   `{"kind": "poll", "tool", "args", "every_minutes": 5..1440}` is checked
   in `flows.polling.poll_trigger_problems` (`not_pollable`,
   `templates_not_allowed` for any `{{`/`}}`, `invalid_arguments` by the
   tool's own serializer); `schema.read_tools_used` includes the trigger's
   tool, so the allowlist, `unavailable_tools`, `drifted` and preflight
   `flows_allowlists` cover it. **Fingerprint refinement:** the trigger
   tool's allowlist entry carries `"poll": true` and only its fingerprint
   covers `poll_items` (`spec_fingerprint(spec, poll=True)`); a read step
   of a tool that merely became pollable keeps its earlier fingerprint
   (pinned in tests), so no approved version drifts. `FlowRun.TriggerKind`
   gains `poll`; `FlowPollState` (workspace FK, `WorkspaceScopedManager`,
   one-to-one with the flow) stores `source_sha256`, `seen` digests
   (`sha256(source_sha256 + key)[:32]`, capped at `FLOWS_POLL_SEEN_MAX`,
   oldest dropped), `baselined_at`, `last_polled_at`, `last_outcome`,
   `failures`. `triggers.sync_trigger` sets `next_run_at = now` for a poll
   trigger (approve, re-enable, restore + re-enable, reset);
   `flows.polling.run_due_polls` (from the tick) claims only
   `trigger_kind="poll"` rows by advancing `next_run_at` by the interval
   (doubling from `FLOWS_POLL_FAILURE_BACKOFF` consecutive failures, at
   most 24 h) and dispatches `flows.tasks.poll_flow`. **Lock refinement:**
   a poll takes a transaction-scoped Postgres advisory try-lock keyed by
   the flow, then the state row with `select_for_update(nowait=True)`;
   either held is `poll_busy` with no read. The advisory lock replaces the
   flow row lock the brief named for the first baseline, so the tick's
   claim (an `UPDATE` of the flow row) never waits behind a slow read. The
   poll re-verifies the version through `engine.verified_allowlist`
   (shared with `_unattended_allowlist`), requires the trigger tool's
   `poll` entry, reads inside `unattended_run("flowpoll:<id>",
   allowed_purposes=frozenset(), allowed_effects={read_tool,
   connector_read} of that tool, on_denied=DenialRecorder(workspace=…,
   source="flows.poll"))` with `request_id_var = "flowpoll:<id>"`, closes
   the context, then baselines (no run) or calls `start_unattended_run(…,
   trigger_kind="poll", run_input={"items", "count", "tool"})` and saves
   the new digests in the same transaction (a refused start saves
   nothing). The first new item is always taken even past
   `FLOWS_POLL_INPUT_MAX_BYTES` (it is bounded by the read's own
   result cap) so a poll always progresses. Outcomes are closed codes;
   `flow.poll` is audited when a run starts or the outcome changes (with
   no state row: once per flow, outcome and day). `POST
   /api/v1/flows/<id>/poll/reset` (owner, web, `deny_if_unattended`)
   deletes the state and makes the flow due; audited `flow.poll_reset`.
   `GET /api/v1/flows/<id>` carries `poll_state` (timestamps, outcome,
   failures; never digests). A Django system check (`flows.E001`) and
   preflight `flows_polls` require `FLOWS_POLL_SEEN_MAX >= 10 x max_items`
   for every pollable read; `flows_polls` also fails an approved trigger
   whose tool is no longer pollable and warns on a late (2 x interval) or
   repeatedly failing poll. With poll runs existing, `poll` in
   `ERROR_SOURCE_TRIGGERS` is live: a failed poll run fires its error flow.
   Also landed here, from branch 3's review: the drain re-checks an error
   row against the source flow's current `error_flow` (joined through the
   source run; a changed, cleared or unverifiable link drops
   `trigger_changed`), and `not_error_flow` / `flow_disabled` drops are
   audited once per flow, code and hour like the cap drops.
6. **Email sends and IMAP IDLE (amends ADR-020 decisions 4 and 6).**
   `channel_send` may now deliver to a paired **email** peer: a new message
   (not a reply) with `Auto-Submitted: auto-generated`, exactly one
   recipient — the peer's paired address, never the account's own — no
   Cc/Bcc/Reply-To, text only, an
   optional sanitised single-line subject shown on the card, the existing
   TLS-only, host-guarded SMTP path, at most once, under the per-peer cap and
   a per-account daily cap counted under a lock on the account row. Everything else in decision 4 holds (decided on
   the web, never executed inside an unattended run, a flow may only
   propose it with a literal peer). Decision 6's "no IDLE" is replaced: an
   email account dials out and, when the server offers IDLE (RFC 2177),
   keeps one session thread under the account's advisory lock, re-arming
   IDLE every 25 minutes and fetching at least every 10 minutes; without
   IDLE, after repeated early failures, or when the owner turns it off, it
   polls every 2 minutes as before. IDLE is spoken on `imaplib`'s documented
   `send`/`socket()` with a `selectors` tick on a blocking socket (never a
   timeout on imaplib's file object, which would poison it; the pre-IDLE
   drain treats `ssl.SSLWantReadError` and `BlockingIOError` as "nothing
   buffered") — no new dependency. The send's claim locks the account row
   and takes the peer row with `nowait`, leaving a send pending for the
   sweep rather than stalling behind a reply in flight. Nothing listens; the cursor,
   screening, dedupe and fencing are the poll path's.

   *As landed (email sends, `feat/p20-email-send`, 2026-12-11):*
   `channels.send.UNSUPPORTED_KINDS` is empty (the mechanism stays); email
   peers join the router's vocabulary and `DESCRIPTION` names e-mail.
   `SendArgs.subject` is optional and normalised by
   `channels.email_config.clean_new_subject` (pure, so `channels.send`
   gains no import of the adapter or the vault; every control, format,
   line- and paragraph-separator character removed, then NFC, whitespace
   collapsed, repeated until stable so it is idempotent);
   longer than 120 characters after that is refused, never cut. A subject
   holding an RFC 2047 encoded-word marker (`=?`) is refused
   `subject_encoded_word` (a client would show a decoded subject other than
   the approved one); `send_new` also neutralises one (`= ?`). An email
   card's arguments always carry a subject (default `Friday`), so it is in
   the arguments' sha256, the snapshot and a "Konu" row of the decision
   dialog (the address never is); any other kind with a non-empty subject
   is refused `subject_not_supported`, and a stored snapshot that breaks
   either rule ends `snapshot_changed`. `EmailAdapter.send_new` shares the
   recipient refusal (`_recipient`: not a clean single address, or the
   account's own -> `refused`), the header builder and the TLS-only
   `_deliver` with `send_reply`; the message carries exactly From, To,
   Subject, `Auto-Submitted: auto-generated`, Date, Message-ID and the
   text/plain MIME headers. `send` still raises `reply_only`. An email
   adapter without `send_new` ends the send `no_adapter`, never a fallback
   to `send`. `CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY` (10) counts the
   workspace's claimed email sends (a workspace has at most one email
   account), at request time and again at claim time. `_claim` locks the
   send, the peer's account and the peer, in that order, for every kind;
   **only the email peer lock is `nowait`** (only the email reply path holds
   a peer lock across I/O), so concurrent chat sends to one contact still
   serialise instead of waiting a minute for the sweep. The lock error
   (`OperationalError`, SQLSTATE 55P03) is caught outside the `atomic()`
   block, after its rollback, so the task ends quietly with the send
   `pending`; any other `OperationalError` still raises. Tests:
   `channels/tests/test_email_send.py` (two-connection races on real
   Postgres for the account cap, a claim meeting a real reply in flight,
   and a chat send that waits).

   *As landed (IMAP IDLE, `feat/p20-imap-idle`, 2026-12-11):* the runner
   asks `channels.runner.session_mode(adapter, account)` every iteration:
   an adapter's own `session_mode(account)` hook decides (a hook that
   raises or answers anything but `stream`/`poll` falls back to the class
   attributes, which still decide for every other kind). `EmailAdapter`
   answers `stream` unless the settings are missing, `idle` is `off`, or
   `email_idle_unsupported_until` / `email_idle_backoff_until` (ISO-8601
   in `state`) is in the future; a running session whose account turns to
   `poll` is stopped. `idle` (`auto`/`off`, default `auto`) is in
   `email_config.SETTINGS_FIELDS` but is not a connection setting
   (`connection_settings`): changing only `idle` never resets the cursor,
   and setting it back to `auto` clears both fallback windows; a change of
   a connection setting clears them with the cursor. `_poll` is now
   `_open` + `_fetch_new` (unchanged behaviour); `run_session` logs in,
   selects read-only, sends `CAPABILITY` (no `IDLE` -> 24 h window,
   outcome `idle_unsupported`, which the runner books as a mode switch
   through the adapter's `fallback_outcomes`, no backoff and no
   `last_error`), then loops: fetch (`mark_ok`), `drain_buffered` (any
   byte -> fetch again first), `FIDLE<n> IDLE`, wait, `DONE`, tagged OK.
   The drain and the reader are as decided; one addition: the reader's
   own `recv` (never imaplib's file) runs with the socket briefly
   non-blocking and treats `SSLWantReadError`/`SSLWantWriteError`/
   `BlockingIOError` as "nothing yet", because a readable TLS socket can
   hold only a non-data record (a session ticket, a key update) and a
   blocking `recv` would then outlive the tick; the socket is blocking
   with no timeout otherwise during IDLE and gets `IO_TIMEOUT_SECONDS`
   back for every command. Untagged `* OK`/`* NO`/`* n EXPUNGE`/`* n
   FETCH` are ignored while idling; `* BYE` -> `server_bye`, a tagged
   `NO`/`BAD` -> `idle_refused`, a line over 8 KB -> `line_too_long`,
   anything else -> `unexpected_response`, EOF -> `closed`, no
   continuation or tagged OK within `IO_TIMEOUT_SECONDS` -> `timeout`. A
   session that ends with a code before the first `+` continuation
   counts in `email_idle_failures`; the third sets the 1 h window; the
   first continuation resets the count. An owner edit of the connection
   settings ends a session with `reconnect` after its next fetch. The
   runner's `stop()`/`shutdown()` and the stale-session stop call
   `StreamSession.request_stop()`, which sets `stop` and
   `shutdown(SHUT_RDWR)`s the socket the session registered with
   `attach_socket`; a session ended that way returns `stopped`. Preflight
   `channels_email_idle` (state only); the `/integrations` email form
   gains the IDLE select. Tests: `channels/tests/test_email_idle.py` over
   `channels/tests/imap_server.py` (a loopback IMAP server on 127.0.0.1,
   TLS with a throwaway P-384 certificate made in the test, and plain
   TCP). Review fixes: with the defaults the 10-minute safety fetch always
   ends an IDLE before the 25-minute re-arm bound, so the **effective
   re-arm is every 10 minutes** (`IDLE_REARM_SECONDS` stays as RFC 2177's
   guard); every selector tick of a quiet IDLE calls `session.mark_ok()`
   (stamped at most once a minute), so `channels_poll`'s 10-minute
   staleness never fires for a healthy IDLE account; bytes left in the
   reader after a re-arm's tagged OK (an `EXISTS` in the same read) mean
   "fetch"; the socket shutdown runs under the session's socket lock; a
   switch from poll to stream drops the poll interval the last good poll
   left (a failure's backoff still holds). A `PATCH` whose `email` object
   omits `idle` sets it back to `auto`, as every omitted setting returns
   to its default.
7. **Subflows stay deferred.** ADR-019 decision 6's subflow rule (pin by
   sha256, fold the child's allowlist) stands, unimplemented: nested resume
   positions for a child's approval steps are not small.

## Consequences
- New `flows` models (`FlowTriggerQueue`, `FlowPollState`), run fields
  (`trigger_depth`) and trigger kinds (`event` now produced, `poll`,
  `error`); new settings with safe defaults; new preflight rows
  `flows_triggers`, `flows_error_flows`, `flows_polls`,
  `channels_email_idle`; the `flows.notified` notice probe. No new app, no
  new import edge, no new dependency, no new listener, no new LLM purpose.
- Threat model (summary). Attacker-controlled data — a feed item, a mail
  matching a search, an event caused by another flow — can make an approved
  flow run, bounded per trigger: event runs by `FLOWS_EVENT_RUNS_PER_HOUR`
  and a per-flow daily cap, the queue cap, depth 3 and the loop-shape rule;
  polls by their interval (≥ 5 minutes) and at most one run per poll;
  webhooks by their per-flow per-minute rate; all of them by the
  per-workspace `FLOWS_RUNS_PER_DAY`. It can change the text an `llm` step sees (fenced) or a
  card proposes (the owner reads the whole text before deciding), and cause
  transient-failure retries (bounded by the per-run sleep cap). It cannot
  add a tool, widen a read's arguments (every poll and scope argument is
  literal), choose a recipient (destination fields stay literal), decide a
  card, make a write repeat, or reach another workspace. A started email
  goes only to an address the owner paired and is decided by the owner on
  the web. IDLE changes latency, not trust: inbound mail is screened and
  fenced exactly as before.
- Residual risk (event triggers): a **cross-flow loop through the card
  sweep**. Flow A has an `approval` step and watches `flows.run_finished`
  of flow B; flow B has no `approval` step and watches `approvals.decided`
  with `decision=expired`. A's run waits on a card; the beat sweep expires
  it (a system emit, depth 0), which starts B at depth 0; B finishing
  starts A at depth 1, which makes a new card, and so on: the beat sweep
  restarts the depth at 0 on every lap, so the depth cap does not stop it.
  Neither flow is refused (`loop_shape` and `self_card` only see one flow).
  It is bounded by `FLOWS_EVENT_RUNS_PER_HOUR` (20) and
  `FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW` (50) per flow, by the card TTL (one
  lap per expiry), by `FLOWS_MAX_PENDING_CARDS`, and by the owner having
  approved both versions; every lap's card is visible on `/approvals`.
  Carrying the originating run's depth onto a beat-sweep expiry of a
  flow-created card would close it and is left for a later change.
- Residual risks: a server that never sends `EXISTS` for new mail is
  caught by the 10-minute safety fetch, not instantly; an email Friday
  starts is not saved to the owner's Sent folder (deferred), so the audit
  row and the card are the record; poll digests reveal nothing about items
  but the item count per poll is visible in the audit.

## Closeout (`chore/p20-closeout`)
- **E2e** `backend/ops/tests/test_flows_channels_v21_e2e.py`, fakes only
  (the real feeds connector over an `httpx.MockTransport` and a fake
  resolver, the real gateway to the fake provider, the fake SMTP server,
  the loopback IMAP server on 127.0.0.1): a transient feed read retried
  then succeeding (two step rows, two `connector.read` rows, `retries=1`);
  a poll baseline then one run carrying only the new item, whose `llm`
  step fails once on a retryable provider error and succeeds (two
  `ModelUsage` rows), one `flows.notified` key whose label is the flow name
  only; a chain of four `flows.run_finished` flows stopping at depth 3 with
  one `flow.trigger_dropped` `reason=depth`; a failed event run firing its
  error flow (ids and closed codes only) and one heartbeat notice without
  the notify text; an `approval` step's email `channel_send` card approved
  on the web and delivered once to the paired address; IMAP IDLE receiving
  `* 5 EXISTS` and the mail entering the pipeline as a fenced, untrusted
  turn on the same connection.
- **Branch 4 review follow-ups.** (a) Every poll moves the digests of the
  items still in the result to the newest end of `seen` (the no-new and
  the started path, `polling._refreshed`), so the cap evicts only items
  that left the read's window and a long-lived item never fires twice.
  (b) The flow and trash lists `select_related("poll_state")` (one query
  for every row; the serializer still pins the state to the flow's
  workspace). (c) `polling._lock` maps only PostgreSQL's
  `lock_not_available` (SQLSTATE 55P03) to `poll_busy`; any other database
  error propagates. (d) The poll holds its transaction and locks across the
  network read, so an owner reset during a poll waits until that poll
  commits -- documented, not changed (the read is bounded by the
  connector's read timeout). (e) A poll flow without a state row (never
  baselined, or reset since) carries `poll_failure` on the flow detail:
  the closed failure code of its latest `flow.poll` audit row unless a
  `flow.poll_reset` came after it ("" in lists, so no per-row query); the
  flow page shows it.
- **Runbook** `docs/runbooks/flows-channels-v2-1.md` gathers every owner
  step (the heartbeat, retries, event triggers and the residual loop, error
  flows, poll sources and intervals, email contacts for sends, the IDLE
  check), the settings, the limits, the preflight rows added in this
  phase, the two-week go/no-go table and the residual risks;
  `docs/runbooks/flows.md` §6 and `docs/runbooks/channels.md` "Known
  limits" are updated in place.

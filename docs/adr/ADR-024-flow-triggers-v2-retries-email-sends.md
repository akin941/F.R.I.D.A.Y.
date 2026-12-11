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
- Residual risks: a server that never sends `EXISTS` for new mail is
  caught by the 10-minute safety fetch, not instantly; an email Friday
  starts is not saved to the owner's Sent folder (deferred), so the audit
  row and the card are the record; poll digests reveal nothing about items
  but the item count per poll is visible in the audit.

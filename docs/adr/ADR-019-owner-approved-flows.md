# ADR-019: Owner-Approved Flows

## Status
Proposed 2026-12-04 — written with the Friday v2 plan
(`docs/research/2026-12-friday-v2-plan.md`, decision v2-d1) and the
Phase 14 brief (`docs/prompts/phase-14-flows/brief.md`); revised the same
day after an independent review (verdict REVISE, 15 points). Becomes
Accepted on the owner's review. Amends ADR-016 decision 1 ("there is no
owner-switchable allow list of unattended actions; a future one needs a new
ADR and threat model") — this is that ADR. Builds on ADR-001, ADR-003,
ADR-004, ADR-008 decision 3, ADR-010 and ADR-015.

## Context
Friday's proactive runs (ADR-016) may read only their own probes and call
one allowlisted model purpose; every read tool, connector call and
approval request is denied while the owner is away. That keeps a scheduler
from becoming a persistence mechanism, but it also means Friday cannot do
what the owner asks of an automation tool such as n8n: "every morning,
read my open pull requests and the weather, summarise them, and propose a
Slack message". The external lessons still hold: OpenClaw's cron and
skills became an attack surface; Hermes defaults unattended approvals to
deny; n8n solves human-in-the-loop with explicit "wait for approval"
steps.

## Decision
1. **A flow runs unattended only from an approved version.** A
   `FlowVersion` is an immutable JSON definition with a sha256 over its
   canonical JSON (sorted keys, `(",", ":")` separators, UTF-8). Only the
   workspace owner, a person, over the web channel (`core.owner_web`),
   approves a version; any edit creates a new draft. The approve call must
   echo the version's sha256 and the hash of the allowlist the owner was
   shown; a mismatch is refused. A run records the version it executed.
   A draft may run only manually, while the owner is present (attended).
2. **The unattended allowlist is computed, stored and narrow.** At
   approval Friday computes the version's *effect allowlist* from its
   definition: each read tool named by a `read` step together with a
   fingerprint of that tool's declared surface (name, argument fields and
   their types, data class, channels, mode, context, scope fields — not its
   code), the gateway purposes of its `llm` steps (closed set
   `flows.*`), the gated tools its `approval` steps may propose, and the
   notice effect if it has `notify` steps. The allowlist is stored on the
   version and shown on the approval screen. A spec whose fingerprint has
   changed since approval is denied until the owner re-approves.
3. **Arguments are bounded, not only tool names.** For every `read` and
   `approval` step the validator classifies each argument as *literal* or
   *derived* (a template). Derived values whose source is untrusted
   (`input` of a webhook run, the output of a connector read, an `llm`
   step) are flagged on the approval screen. They are **refused at
   validation** for *scope* and *destination* fields — a field a tool's
   spec declares in `scope_fields` (repository, mailbox, calendar, path,
   entity) or `destination_fields` (recipient, URL, channel, repository to
   write) — unless the value is pinned by a literal or by an owner-set
   flow variable. Each tool's own `execute` keeps its scope check
   (`out_of_scope`) as the second line.
4. **Writes are always cards.** A flow's `approval` step creates an
   `ApprovalRequest` (origin `flow`, requested channel web) for a gated,
   proposable tool named in the allowlist, with snapshotted arguments, and
   pauses the run (`waiting`). The card shows which fields are derived and
   from what. The request is decided by the owner on `/approvals` like any
   other; a flow, a model, a channel or another flow can never decide it.
   At most `FLOWS_MAX_PENDING_CARDS_PER_RUN` (1) and
   `FLOWS_MAX_PENDING_CARDS` per workspace (5) pending flow cards exist; a
   run that would exceed them fails (`card_limit`), so a flow cannot flood
   the owner into rubber-stamping. Rejection or expiry ends the branch.
   Resume: `approvals` cannot import `flows`; it calls a decision-listener
   registry (like `tools.registry.notify_async_read`), and `flows`
   registers the listener that dispatches the resume task. (Implemented as a
   `post_save` receiver on `ApprovalRequest`, the harness pattern; the run
   writes its waiting state right after the card is created, re-checks the
   card for an early decision, and a sweep re-dispatches lost resumes. The
   run's wall-time budget applies per segment: it restarts on resume.)
5. **The context is opened inside the run task.** The unattended
   `ContextVar` does not cross a Celery hop, so the flow-run task (and the
   resume task) re-reads the version from the database, re-verifies its
   sha256, recomputes the allowlist, compares it with the stored one, and
   only then opens `unattended_run` with it. The dispatch payload carries
   ids only. Schedule triggers fire from a separate flows beat entry that
   runs outside any proactive context; the flow-run task is not added to
   the proactive `allowed_tasks`.
6. **Flows cannot extend themselves.** No step kind creates, edits,
   approves or enables a flow, a schedule, a skill, a connector binding,
   a credential or a memory block ("cron cannot create cron"). An
   unattended flow run's actor is the owner, but its channel is `flow` (a
   distinct constant, added to `READ_CHANNELS` only for the read tools an
   approved version names), so no owner-over-the-web gate
   (`require_owner_web`) can be satisfied from inside a run. A manual,
   attended run of a draft (the owner pressed "Run" over the web) uses the
   web channel for its reads, like a chat turn, and records `via=flow_run`
   on its audit rows. The assistant may draft a definition as a
   proposal; saving or approving it is the owner's web action. A
   `subflow` pins its child by version sha256 and the child's allowlist is
   folded into the parent's at approval; the error flow has its own
   approved version and allowlist and receives the failure as untrusted
   input. Event triggers carry a depth counter (≤ 3) so flows cannot loop
   through each other.
7. **Bounded.** Per-flow and per-workspace budgets: runs per day, executed
   steps per run (`FLOWS_MAX_EXECUTED_STEPS`, counting every loop
   iteration), total stored output per run, wall time per run, LLM tokens
   per day (through the gateway's budgets), output bytes per step, pending
   cards (decision 4). Exceeding any ends the run as `failed` with a
   closed error code.
8. **Untrusted data stays data, and personal data stays personal.** Step
   outputs from a connector, a webhook body or a model are fenced in
   prompts and never select a tool or an approval decision. An `llm` step
   whose context includes a `personal` read routes to personal-data
   providers only (ADR-008 decision 3, the chat router's existing rule).
   `notify` renders as plain text.
9. **Every effect is attributable.** Each flow step runs inside an
   audit-correlation scope carrying the flow-run id; read tools' own audit
   rows (`connector.read` and others) and denial rows record it, so the
   audit view can list every effect of one run and the go/no-go check can
   be computed.
10. **Webhooks** (branch 3): HMAC-SHA256 over timestamp + body with a
    5-minute replay window and a nonce cache, constant-time compare, a
    body size cap, rate limiting before any database work, the per-flow
    secret stored encrypted (Fernet with `FRIDAY_CREDENTIAL_KEY`; until
    the Phase 15 vault lands the secret is shown once and stored
    encrypted the same way). Loopback still means any local process or
    browser page can reach the endpoint; the HMAC is the control. The local
    Caddy forwards no `/api/v1/flows/hooks/` path; exposing it (the VPS
    plan) needs an explicit matcher and per-IP limits in front of the
    per-flow rate.

## Consequences
- The deny-by-default guard stays the mechanism; the allowlist is the
  only way through it, computed from a reviewed definition rather than
  switched on. `deny_if_unattended(effect)` without a subject keeps
  denying everything (a regression test pins it).
- The owner sees every unattended effect on the audit view per flow run.
- Threat model (summary): attacker-controlled input (web pages, emails,
  webhook bodies, connector data) can steer an `llm` step's text, the
  outcome of `when` conditions and the number of `foreach` iterations —
  the step graph itself is fixed and every iteration is bounded by
  decision 7. It cannot change which tools run, widen a read's scope or a
  write's destination (decision 3), decide a card, or exceed the card
  caps. A stolen webhook secret can trigger runs only within the flow's
  budget.

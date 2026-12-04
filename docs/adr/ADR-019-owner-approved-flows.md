# ADR-019: Owner-Approved Flows

## Status
Proposed 2026-12-04 — written with the Friday v2 plan
(`docs/research/2026-12-friday-v2-plan.md`, decision v2-d1) and the
Phase 14 brief (`docs/prompts/phase-14-flows/brief.md`). Becomes Accepted
on the owner's review. Amends ADR-016 decision 1 ("there is no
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
1. **A flow runs only from an approved version.** A `FlowVersion` is an
   immutable JSON definition with a sha256. Only the workspace owner, a
   person, over the web channel (`core.owner_web`), approves a version;
   any edit creates a new draft. A run records the version it executed.
2. **The unattended allowlist is computed, stored and narrow.** At
   approval Friday computes the version's *effect allowlist* from its
   definition: the read tools named by its `read` steps and the gateway
   purposes of its `llm` steps (from a closed set, `flows.*`). The
   allowlist is stored on the version and shown to the owner on the
   approval screen. An unattended flow run opens `unattended_run` with
   that allowlist: `deny_if_unattended(effect, subject=...)` lets through
   exactly the (effect, subject) pairs in it and denies everything else
   as before, audited the same way.
3. **Writes are always cards.** A flow's `approval` step creates an
   `ApprovalRequest` (origin `flow`, requested channel web) for a gated,
   proposable tool with snapshotted arguments, then pauses the run. The
   request is decided by the owner on `/approvals` like any other; a
   flow, a model, a channel or another flow can never decide it.
   Proposing is allowed in the run's allowlist only for the tools its
   version names. Rejection or expiry ends the branch.
4. **Flows cannot extend themselves.** No step kind creates, edits,
   approves or enables a flow, a schedule, a skill, a connector binding,
   a credential or a memory block ("cron cannot create cron"). The
   assistant may draft a flow definition as a proposal; saving it as
   approved is the owner's web action.
5. **Bounded.** Per-flow and per-workspace budgets: runs per day, steps
   per run, wall time per run, LLM tokens per day (through the gateway's
   budgets), output bytes per step. Exceeding any ends the run as
   `failed` with a closed error code.
6. **Untrusted data stays data.** Step outputs that came from a connector,
   a webhook body or a model are fenced in prompts and never select a
   tool, a URL outside an allowlist, or an approval decision. A webhook
   trigger's body reaches steps only as fenced input.

## Consequences
- The deny-by-default guard stays the mechanism; the allowlist is the
  only way through it, computed from a reviewed definition rather than
  switched on.
- The owner sees every unattended effect on the audit view per flow run.
- A compromised model or connector can, at most, make an approved flow's
  reads return different data and propose a card the owner declines.
- Threat model (summary): attacker-controlled input (web pages, emails,
  webhook bodies) can steer an `llm` step's text, but not the step graph,
  the tools, the allowlist or a decision. A stolen webhook secret can
  trigger runs only within the flow's budget.

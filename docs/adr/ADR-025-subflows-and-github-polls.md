# ADR-025: Subflows and GitHub Poll Sources

## Status
Proposed 2026-12-11 — written with the Phase 21 brief
(`docs/prompts/phase-21-subflows-github/brief.md`) and committed with it on
`docs/p21-brief`; revised the same day after the brief's independent
review (REVISE). Each implementing branch adds an "As landed" note to the
decision it implements. Becomes Accepted on the owner's review after the
Phase 21 closeout. **Amends ADR-019** decision 6 (the subflow rule made
concrete; one exception to "a run cannot start a run"), **ADR-024**
decisions 2 (one depth for event and subflow links) and 7 (subflows are no
longer deferred), and **ADR-010** decision 4 (a Friday-owned reduction and
error classification of an MCP read). Builds on ADR-001, ADR-003, ADR-004,
ADR-009, ADR-016 and ADR-021.
Amended 2026-12-11 by the closeout (`chore/p21-closeout`): decisions 1–5
have landed (branches merged at `2d7baf10`, `7ca25d59`, `ec10b44a`); the
e2e, the owner runbook (`docs/runbooks/flows-subflows-github.md`) and the
review follow-ups are recorded in "Closeout". Still **Proposed**: becomes
Accepted on the owner's review (the two-week go/no-go in the runbook, and
the expected version-3 commit recording the live GitHub schemas, are the
owner's).

## Context
ADR-019 decision 6 sketched subflows in one sentence — "a `subflow` pins its
child by version sha256 and the child's allowlist is folded into the
parent's at approval" — and ADR-024 decision 7 deferred them because a
child's `approval` steps would need nested resume positions (a run resumes
by top-level index only). Taken literally, "folded into the parent's" would
also widen the **parent's** unattended context with the child's tools,
letting the parent's own steps use them. Separately, Phase 20's poll
triggers cannot watch GitHub: the connector has no issue or pull-request
list read, and the official `github-mcp-server` answers JSON-in-text with no
structured content, so even its existing reads have no reduced structure a
poll can key on. Both are owner-requested and share one threat model:
**reuse and new sources may change when an approved flow runs and what text
it carries, never which effects any run has.**

## Decision
1. **A subflow is a child run of a pinned callee, not an inline call.** A
   flow is callable only when its approved version has the trigger
   `{"kind": "subflow", "inputs": [...], "output": "<step>"}` (such a flow
   never runs on a schedule, event, poll or webhook). A caller's top-level
   `subflow` step names the callee by a **literal** flow id and maps
   `input` names to literals or templates. At run time the step creates a
   child `FlowRun` (`trigger_kind=subflow`, `parent_run`, depth + 1) in the
   same workspace and the parent waits on it exactly as it waits on a card;
   the child runs in its own task, from its own verified approved version,
   inside its **own** `flowrun:<child>` unattended context. When the child
   ends, the parent resumes at its next top-level step with the child's
   bounded, scrubbed output (`{"run_id", "status", "output",
   "output_truncated"}`), which is untrusted, derived data (also when the
   callee's `output` is a `read` step); a declared input the caller omits
   is `null`. No nested resume position exists: each run keeps its own
   top-level one. **No task is published from inside a run:** the Celery
   publish guard denies every task outside `PROACTIVE_UNATTENDED_TASKS`
   while a context is open, and that list is not widened. Creating the
   child only writes rows; the child's `execute_run` and the parent's
   `resume_parent` are published by the flows task after the engine has
   left its context, with the tick's sweep as the backstop.

   *As landed (`feat/p21-subflow-steps`):* `flows/subflows.py` owns the
   child (`start_child`, `resume_parent`, `dispatch_after`, `sweep`).
   `FlowRun` gains `parent_run`, `subflow` (`parent_step`, `budget_in`,
   then `budget_out`, `result`, `result_truncated` merged in by the child's
   terminal write with jsonb `||`, never replaced), `segment_started_at`
   and `republished_at`, all in one migration (`flows` 0010). The child
   is requested by the workspace owner and runs from the callee's
   approved version even when the root is a manual draft run. The editor
   lists callable flows at `GET /api/v1/flows/subflow-targets`; a flow's
   detail shows `called_by` and `subflow_warning`, a run's detail its
   `parent_run` and `subflow_runs`. Settings: `FLOWS_SUBFLOW_STEPS_MAX`
   (5), `FLOWS_SUBFLOW_INPUT_MAX_BYTES` and
   `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` (8192 each).
2. **Pin, review, drift — but never fold into the context.** Approving a
   caller stores, per callee, an allowlist entry `subflow:<callee id>` whose
   fingerprint is the callee's approved version sha256 and its stored
   allowlist hash. The parent's context gains exactly the pair
   `("subflow", <callee id>)`; the callee's reads, purposes and cards stay in
   the child's context. The version review shows the callee trees' effects
   (folded for the owner's eyes), and the echoed allowlist hash covers the
   pins. A callee approved with a different definition or allowlist, or
   retired, trashed or purged, drifts every approved caller
   (`allowlist_drift`, fail closed) until the owner re-approves it;
   re-approval is bottom-up. The pin is content-addressed: re-approving a
   byte-identical callee is not drift. Drift is **transitive**: the
   caller's drift check also verifies each callee's own allowlist
   recursively (a helper in `flows.approval` that checks status, sha256,
   allowlist equality and read-tool fingerprints, but **not** whether the
   callee is enabled), so a changed read-tool spec or a re-approved
   grandchild drifts every ancestor, while a disabled callee at any depth
   drifts nothing and only fails its call step `subflow_unavailable`.
   **No approval is inherited:** a caller's approval approves nothing in a
   callee (whose version the owner approved separately) and a callee's
   `approval` steps create their own cards, decided on the web like any
   other. "A run cannot start a run" (`start_unattended_run`'s guard) is
   unchanged; the single exception is the pinned child, allowed by the
   `("subflow", id)` pair of the approved definition.

   *As landed (`feat/p21-subflow-steps`):* the pin is
   `"<sha256>:<allowlist hash>"`; `flows.approval.drifted(stored, *,
   workspace_id)` now takes the workspace (every caller updated) and
   delegates to `drift_chain`, which names the deepest drifted flow for
   preflight. A pin found at the depth cap whose version still names
   further callees is drift (fail closed). The callee lookup is scoped to
   the caller's workspace (`for_actor()` at save and review). The version
   review (`preview_version`) now takes the acting user so it can add
   `subflow_not_callable` and `subflow_input_mismatch` (which block
   approval, not the save) and returns the folded `subflows` trees.
3. **One depth, shared budgets, one error flow.** A child's depth is its
   parent's + 1 and the existing cap of 3 (ADR-024 decision 2) bounds event
   and subflow links together; cycles and over-deep chains are refused at
   save and approval over the graph of approved versions (under a
   per-workspace advisory lock, so two concurrent approvals cannot each
   close half a cycle), and refused again at run time by walking the parent
   chain. The Phase 20 `loop_shape` rule follows the call graph (a flow
   watching expired cards may not call a callee tree that makes cards), and
   the drain's `self_card` drop follows a card's run up the parent chain. A call tree shares the parent's
   executed-step, stored-output and retry-sleep budgets, and the child's
   first segment gets only the parent's remaining wall time (later segments,
   after a card or a return, get a fresh one, as every resume does). A child
   counts against the daily run cap. A child enqueues no `flows.run_finished`
   trigger rows and no error row; its failure fails the parent's step
   (`subflow_failed`), its cancellation (including a rejected or expired
   card inside it) cancels the parent (`subflow_cancelled`), and only the
   root fires its error flow, once, with the deepest child's code carried up
   level by level. A child's `step_count` is cumulative over the tree (the
   counter is shared). The `subflow` step is never retried. Every resume claim (card or child) refreshes
   `started_at`, so the stuck-run reaper measures the current segment, not
   the wait; the tick's republish of a stuck child or a lost resume is
   capped at once per 5 minutes per run. Cancelling a
   parent cancels the parent first, then its child, and withdraws the
   child's card.

   *As landed (`feat/p21-subflow-steps`), two deviations from the text
   above, both from the round-3 review:* resume claims do **not** refresh
   `started_at` (so a run's `now` root and its recorded start stay
   stable); every claim sets a new nullable `segment_started_at` instead,
   and the reaper measures that (falling back to `started_at` on older
   rows). The republish cap is a nullable `republished_at` column claimed
   by a conditional UPDATE, not a key in the run's JSON. An unattended
   root re-verifies its allowlist on every resume, so a callee re-approved
   or trashed while its child waits ends the root `allowlist_drift`
   (its step still records the child's outcome); a manual root ends
   `subflow_failed` / `subflow_cancelled`. The error-flow input gains
   `subflow_error_code`. Preflight adds `flows_subflows`.
4. **MCP reads may declare a Friday-owned reducer and error classifier
   (amends ADR-010 decision 4).** A sync read of an MCP manifest may
   declare `reduce(result) -> structure | None`: applied in the read
   pipeline for every channel, it replaces the server's text with a closed,
   bounded projection, so raw server text never reaches a prompt, a flow or
   a log for that tool. Any read may declare `classify_error(result)`,
   which maps an `isError` result to `rate_limited` or `tool_error` only
   (server text is inspected in memory, never stored). A poll whose read is
   `rate_limited` ends `poll_rate_limited` — not a failure (no failure
   count, no doubling) — and is not polled again until
   `last_polled_at + FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` (60); a stale
   one polls normally. In a flow step a rate limit stays a non-retried
   refusal (ADR-024 decision 1 unchanged).
5. **GitHub issues and pull requests are poll sources over the existing MCP
   connector.** Two new reads, `github_issues` (`list_issues`) and
   `github_pull_requests` (`list_pull_requests`), are added to the server's
   `--tools`, the bridge's `BRIDGE_ALLOWED_TOOLS` and the manifest (version
   2) with reconstructed schema pins (GraphQL `list_issues`, REST
   `list_pull_requests`) that the owner's first pin check confirms or
   disables (fail closed; a mismatch is sticky per manifest version, so the
   expected follow-up commit recording the live schemas bumps the manifest
   to version 3). Both are `flow_read` and pollable (`items`, key `number`,
   at most 20) only because Friday always requests newest-created-first
   order; a tool whose schema cannot express that is not pollable. Their reducer keeps only number,
   cleaned title, state, author login, a few labels, timestamps, comment
   count and (for PRs) draft/base/head — **no body, no URL**; the result
   always fits the connector's text cap, so a poll is never truncated. An
   item fires when it **first becomes visible in the newest-N window** and
   its number is unseen; a seen number never fires again, whatever is
   edited. An unseen item created before the baseline (minus a 300 s skew)
   that slides into the window is marked seen without firing, and so is an
   unseen item with an empty or unparseable creation time (fail closed,
   counted in the poll's audit row); more than N arrivals between two polls
   are partly never seen (documented). The repository allowlist is the workspace's registered
   `HarnessRepo`s (the existing scope check, before any network call); the
   arguments are literal. The PAT stays in the sidecar (now with
   `issues: read`); Friday gains no secret, no native client and no
   conditional requests (headers are not visible through the server).

   **As landed (decisions 4-5, branch 3 `feat/p21-github-polls`,
   2026-12-11).** `ToolPolicy.reduce` / `classify_error`
   (`connectors.manifest`; `validate_manifest` refuses `reduce` off a sync
   read of an MCP manifest and `classify_error` on a write) are applied in
   `connectors.reads.perform_read` right after the `isError` check
   (`classified_error`, also used by the async-read worker; `reduced_result`
   for every non-`as_data` call: `texts=()`, a reducer exception is
   `tool_error`). Only `github_issues` and `github_pull_requests` declare
   them (pinned by a test over every manifest). Their reducers
   (`connectors.github.reduce_issues` / `reduce_pull_requests`) accept a
   list or an object holding `issues` / `pull_requests` / `pullRequests` /
   `items` / `nodes`, and fit 20 items to `CONNECTOR_RESULT_MAX_CHARS` by
   titles → 60 and dropping labels; two last-resort cuts (titles → 30,
   branch names dropped) and a cap of 80 characters on a reduced branch
   name guarantee the fit for any input (not reachable with ordinary
   titles). `orderBy`/`direction` (issues) and `sort`/`direction` (PRs) are
   single-choice serializer fields with defaults, so every call carries
   them; `manifests.github.list_poll_items` gives a list read
   `poll_items` only when `newest_first_problems` finds the ordering
   expressible in its pinned schema. `PollItems.created_field`
   (`tools.registry`) enters `spec_fingerprint(poll=True)` only when set
   (Phase 20 poll fingerprints pinned unchanged). In `flows.polling`:
   `rate_limited` → `poll_rate_limited` (`DEFERRED_OUTCOMES`), the claim's
   `until > now` deferral (`rate_limit_until`), the skew guard
   (`_skip_reason`: `old` / `undated`; skipped digests are marked seen with
   the same commit as the poll's other seen update, so a throttled start
   marks nothing), `skipped_undated` in the `flow.poll` metadata only when
   non-zero (earlier rows keep their exact shape), and `extract_items`'s
   `poll_shape` for no structure without a cut. Preflight:
   `connectors_github_polls` (no enabled binding is a WARN owner step like
   `unchecked`), the `flows_polls` rate-limit WARN (a deferred flow is not
   "late" before its next allowed poll), and the owner-gated
   `--github-probe` row `github_probe` (joins the existing
   `FRIDAY_OWNER_PROBE` prompt; not a model call, so it also runs with
   `--no-model-calls`). No migration.
   Review follow-ups (same branch): the classifier also matches GraphQL's
   primary-limit text ("rate limit already exceeded") and its error type
   `RATE_LIMITED` (a whole, case-sensitive token). Only a limit the
   *provider* answered defers a poll for 60 minutes: `ConnectorError` /
   `ReadToolError` carry `upstream` (set for a classified rate-limit text
   and an HTTP 429 in the HTTP, web-search and web-fetch bridges), and
   `flows.polling._read` maps only `rate_limited` + `upstream` to
   `poll_rate_limited`. Friday's own local limiters
   (`CONNECTOR_HTTP_PER_MINUTE`, the web search/fetch hourly caps, a cache
   outage) keep the Phase 20 outcome `read_refused` (a failure, normal
   interval and doubling) -- the brief mandates the deferral for the
   provider's limits ("the HTTP bridges' 429 included"), not for
   Friday's own short windows, where an hour's wait would be out of
   proportion. A rate-limited *first* poll (no state yet) creates an
   unbaselined `FlowPollState` (`source_sha256=""`, nothing seen,
   `baselined_at` null) recording only the deferral, so the claim defers
   it too; the next good read baselines it. Preflight `flows_polls`
   measures a stale rate limit's lateness from `last_polled_at` again.

## Consequences
- New `flows` fields (`FlowRun.parent_run`, `FlowRun.subflow`), trigger kind
  `subflow`, step kind `subflow`, module `flows.subflows`, endpoint
  `GET /api/v1/flows/subflow-targets`, audit `flow.subflow_started`,
  preflight rows `flows_subflows` and `connectors_github_polls`, the owner
  probe `--github-probe`; new `ToolPolicy` hooks `reduce` and
  `classify_error`; two GitHub reads; settings `FLOWS_SUBFLOW_STEPS_MAX`,
  `FLOWS_SUBFLOW_INPUT_MAX_BYTES`, `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES`,
  `FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES`, `FLOWS_POLL_CREATED_SKEW_S`;
  `PollItems.created_field`. No new app, import edge,
  dependency, listener, secret or LLM purpose.
- Threat model (summary). Attacker-controlled data — an issue or PR title on
  a public repository, a webhook body or connector item mapped into a
  callee's input, a callee's step output — can make an approved flow run
  (bounded by the poll interval, one run per poll, the daily run cap), steer
  `when` conditions and therefore whether a pinned callee is called
  (bounded by the per-definition subflow cap, the depth cap and the shared
  step budget), change the text an `llm` step sees (fenced) or a card
  proposes (read by the owner), and make a poll wait an hour by provoking
  rate-limit text. It cannot choose the callee, add an effect to any run,
  widen a repository or any scope/destination field, decide or pre-approve
  a card, make a write repeat, loop through subflows, reach another
  workspace, or see the PAT.
- Residual risks: re-approval fatigue (every callee change drifts its
  callers; mitigated by the folded review and the preflight list); a callee
  with an `approval` step called from a busy root yields one card per call
  (bounded by the pending-card caps); the rate-limit classifier is a text
  heuristic (fails safe both ways); the GitHub schemas are reconstructions
  until the owner's pin check; a spammed public repository still costs one
  run per poll and whatever model budget the flow spends on it, and a burst
  beyond the window is partly missed; the loop a subflow would add (a
  caller watching expired cards calling a card-making callee) is refused by
  the call-graph `loop_shape` and the parent-chain `self_card`, while the
  ADR-024 card-sweep loop between independent flows is unchanged (and a
  callee may now sit on either side of it, under the same caps).

## Closeout (`chore/p21-closeout`)
- **E2e** `backend/ops/tests/test_subflows_github_e2e.py`, fakes only (the
  real GitHub connector against the in-process fake `github-mcp-server`,
  the real gateway to the fake provider, the fake SMTP server; the
  `connect` guard and the proactive Celery publish guard on, zero
  unattended denials): a scheduled root -> callee -> grandchild returning
  the output, sharing one executed-step budget, refusing a fourth link at
  save and a depth-4 call at run time; a `github_issues` poll baseline,
  then one run on a new issue whose callee reads through a grandchild,
  summarises with an `llm` step that sees the fenced title and never the
  body, and stalls the parent on its own `channel_send` card -- approved
  on the web, one mail, the parent resumed (one `flows.notified` key); a
  second issue whose grandchild read fails, firing the root's error flow
  once with `subflow_error_code`; a rate-limit text deferring the poll an
  hour; a changed grandchild blocking the root until re-approved
  bottom-up.
- **Review follow-ups.** (a) A worker that dies between a run's terminal
  UPDATE and `record_finished` left no `flow.run_finished` row, and a
  redelivery no-ops: `flows.services.backfill_finished_audits`, run by the
  tick, records it (metadata `backfilled: true`) for `succeeded` /
  `failed` runs that finished between 5 minutes and 1 day ago, at most 200
  per tick, already-recorded runs excluded in SQL and each run locked and
  re-checked (idempotent); `cancelled` runs are left alone (an owner
  cancel records `flow.run_cancelled`). (b) Both parks (a card, a child)
  stamp `segment_started_at` in the parking UPDATE, so
  `flows.subflows.wait_started` is the park time and the child-missing
  grace and the lost-resume checks measure from the park; no migration.
  (c) The engine's terminal UPDATE finishes only a run the call still
  owns (`running`, or `waiting` after its own park): a stuck-run reaper's
  `timeout` written first stands and `flow.run_finished` is recorded once.
- **Runbook** `docs/runbooks/flows-subflows-github.md` gathers every owner
  step (the PAT's `issues: read`, the sidecar rebuild, the first pin check
  and the expected version-3 schema commit, the probe, building subflows
  bottom-up and GitHub poll flows), the settings, the limits, the
  preflight rows, the error codes, the two-week go/no-go table and the
  residual risks; `docs/runbooks/flows.md` §6 "Known limits" is updated in
  place.

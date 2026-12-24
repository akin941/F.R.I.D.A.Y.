# Runbook — subflows and GitHub poll sources (Phase 21)

Status: written with `chore/p21-closeout` (2026-12-11), after the three
Phase 21 feature branches merged into `integ/phase-13` (ADR-025, Proposed;
becomes Accepted on the owner's review). It gathers every owner step and
limit of the phase in one place; the details stay where they were written —
`docs/runbooks/flows.md` §2d (poll triggers, GitHub included) and §2e
(subflows), and `docs/mcp/github.md` (the connector, its pins and the PAT).

**Everything here that touches GitHub is an owner step.** The implementing
agents made no real network call: the GitHub tools ran against the
in-process fake `github-mcp-server` (`connectors/tests/fakes.py`, the SDK's
own server over an ASGI transport behind the client seam), HTTP shapes
against `httpx.MockTransport`, model calls against the fake provider. No
agent used a PAT, rebuilt the sidecar or ran the probe. Agents and CI run
`make preflight` / `--no-model-calls` only.

Sources: `docs/prompts/phase-21-subflows-github/brief.md` (D1–D10),
`docs/adr/ADR-025-subflows-and-github-polls.md` (decisions 1–5, their "As
landed" notes, "Closeout").

Contents: 1 what changed · 2 owner steps · 3 settings · 4 limits ·
5 preflight rows · 6 error codes · 7 go/no-go · 8 residual risks ·
9 test evidence.

## 1. What changed (one paragraph per branch)

- **Brief** (`docs/p21-brief`, merge `3ef0b928`). The brief and ADR-025
  (Proposed).
- **Subflow steps** (`feat/p21-subflow-steps`, `2d7baf10`). A flow whose
  approved version has the trigger `{"kind": "subflow", "inputs": […],
  "output": "<step>"}` is callable; a caller's top-level `subflow` step
  runs it as a **child run** of the callee's approved version, in its own
  unattended context, and waits on it like on a card. Approving a caller
  pins each callee (`subflow:<id>` with the callee's sha256 and allowlist
  hash); a changed callee — at any depth — makes the caller refuse
  `allowlist_drift` until re-approved bottom-up. One depth cap of 3 for
  event and subflow links, shared step/output/retry budgets, one error
  flow (the root's). The flow list's error-flow warning costs one query
  (D8). Preflight `flows_subflows`.
- **GitHub polls** (`feat/p21-github-polls`, `7ca25d59`). Two new GitHub
  reads, `github_issues` (`list_issues`) and `github_pull_requests`
  (`list_pull_requests`), manifest version 2 with **reconstructed** schema
  pins, both flow reads and pollable (key `number`, ≤ 20, newest created
  first). A Friday-owned reducer keeps number, cleaned title, state, author
  login, a few labels, timestamps, comment count (PRs: draft/base/head) —
  never a body or URL. A provider rate limit ends a poll
  `poll_rate_limited` (deferred an hour, not a failure). Preflight
  `connectors_github_polls`, the `flows_polls` rate-limit WARN and the
  owner probe `preflight --github-probe`.
- **Subflow UI** (`feat/p21-subflow-ui`, `ec10b44a`). The editor's callee
  picker (`GET /api/v1/flows/subflow-targets`), "called by" and the
  subflow warning on the flow page, the folded callee trees in the version
  review, and parent/child links on run pages; the review follow-ups
  (wait staleness from the segment start, the targets filter,
  `flow.run_finished` recorded once per run).
- **Closeout** (`chore/p21-closeout`). The cross-app e2e (§9); the review
  minors: a missing `flow.run_finished` row is backfilled by the tick
  (§4), both parks stamp the park time so the subflow staleness checks
  measure from it, and a run the stuck-run reaper ended `timeout` keeps
  that result even if its worker later finishes; this runbook.

## 2. Owner steps

Do them in this order. Subflows (§2.5) need none of the GitHub steps.

### 2.1 Give the PAT `issues: read`
On GitHub → Settings → Developer settings → Fine-grained tokens, edit the
token Friday's sidecar uses: add **Issues: Read-only**, keep the other
permissions (`contents: read`, `pull_requests: write`, `actions: read`,
`metadata: read`) and keep **only the registered repositories** (the
`HarnessRepo`s). If GitHub issues a new value, replace
`GITHUB_PERSONAL_ACCESS_TOKEN` in `deploy/docker/.env` (never in a
commit). Pull requests need no new permission (`pull_requests: write`
covers the list).

### 2.2 Rebuild and restart the GitHub sidecar
The new `--tools` list (`…,list_issues,list_pull_requests`) and
`BRIDGE_ALLOWED_TOOLS` ship in `deploy/docker/compose.yml`:

```
docker compose -f deploy/docker/compose.yml up -d --build github-mcp
```

Then restart `web` and `worker` if they run an image from before this
phase.

### 2.3 The first pin check (expect a mismatch)
On `/connectors`, re-check the **GitHub** binding (or turn it off and on)
and read its pin report. `github_issues` and `github_pull_requests` are
this repo's reconstruction of the v1.12.2 schemas; they will **most
likely be `mismatch`**. That is the fail-closed path working: both tools
stay disabled (`connector.pin_mismatch` in the audit log), every other
GitHub tool keeps working, and preflight `connectors_github_polls` FAILs.

A mismatch is sticky **per manifest version**, so re-checking again does
not clear it. The fix is one reviewed commit (by an implementing agent,
reviewed like any branch) that:
1. records the live `tools/list` `inputSchema` of `list_issues` and
   `list_pull_requests` (copy it from the sidecar — the pin report shows
   which tools differ; the schema text holds no secret) in
   `SERVER_SCHEMAS` (`backend/connectors/manifests/github.py`);
2. adjusts the argument serializers, the reducer fixtures and
   `connectors/tests/fakes.py` to the live shapes, and re-checks that the
   live schema can still ask for newest-created-first order
   (`newest_first_problems`; if not, that tool ships without
   `poll_items` and is no longer pollable);
3. bumps `MANIFEST.version` to **3** and updates `docs/mcp/github.md`
   ("Pin provenance") and the e2e/connector tests.

After it is deployed, re-check the binding: both tools `ok`, preflight
`connectors_github_polls` PASS. GitHub polls count toward the go/no-go
(§7) only from that commit on.

### 2.4 Optional live probe
```
FRIDAY_OWNER_PROBE=1 docker compose -f deploy/docker/compose.yml exec web \
  uv run python manage.py preflight --github-probe
```
Answer `yes` on the TTY. One `github_issues` read (`perPage=1`) on the
first registered repository, over the web channel (one `connector.read`
row); the row `github_probe` prints the outcome code and the item count
only. Without the gate the row is `WARN owner step` and nothing is called.

### 2.5 Build a subflow (bottom-up)
1. Create the **callee**: trigger `{"kind": "subflow", "inputs": ["title"],
   "output": "s"}` and its steps (e.g. an `llm` step `s` with `"data":
   "{{ input.title }}"`). Approve it and keep it on.
2. Create the **caller**: pick the callee in the editor (the picker lists
   only callable flows), map its inputs (literals or templates), approve
   it. The review shows the callee's tree and its effects; the caller's
   approval approves nothing inside the callee — a callee's `approval`
   step makes its own card, which you decide on `/approvals` while the
   caller waits.
3. **After changing a callee**, every caller above it refuses unattended
   runs (`allowlist_drift`) until re-approved. Re-approve **bottom-up**:
   the callee's direct callers first, then theirs, up to the roots.
   Preflight `flows_subflows` FAILs per root and names the deepest drifted
   flow; the flow page shows `subflow_drift`. Re-approving the root alone
   does not help while a middle caller still pins the old callee.
   Re-approving a byte-identical callee is not drift. Turning a callee off
   is not drift either: the caller's step fails `subflow_unavailable`.

### 2.6 Build a GitHub poll flow
After §2.1–§2.3 (both tools `ok`):

```json
{"kind": "poll", "tool": "github_issues",
 "args": {"owner": "<org>", "repo": "<repo>", "perPage": 20},
 "every_minutes": 15}
```

(`github_pull_requests` takes `"state": "all"` or `"open"`.) The repository
must be a registered `HarnessRepo` of the flow's workspace
(`out_of_scope` otherwise, before any call). The first poll baselines; each
later poll starts at most one run with the issues/PRs that newly appeared
in the newest-`perPage` window. Use `input.items` as an `llm` step's
`data` (fenced) or in a `notify` (plain); the title is untrusted text.
Interval: 10–30 minutes is plenty; GitHub's REST/GraphQL limits are far
above one call per poll, and a rate limit defers the flow an hour.

### 2.7 Go/no-go
Run §7 over two weeks with the heartbeat enabled
(`docs/runbooks/flows-channels-v2-1.md` §2.1).

## 3. Settings (all in the root `.env.example`, safe defaults)

| Setting | Default | What it bounds |
|---|---|---|
| `FLOWS_SUBFLOW_STEPS_MAX` | 5 | `subflow` steps per definition |
| `FLOWS_SUBFLOW_INPUT_MAX_BYTES` | 8192 | a child's rendered, scrubbed input (`limit_exceeded`) |
| `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` | 8192 | a child's returned output (over it: `output` null, `output_truncated` true — not a failure) |
| `FLOWS_EVENT_MAX_DEPTH` | 3 | depth of event **and** subflow links together |
| `FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` | 60 | wait after `poll_rate_limited` |
| `FLOWS_POLL_CREATED_SKEW_S` | 300 | clock skew allowed when an item older than the baseline slides into the window (marked seen, never fired) |

Unchanged and shared by a whole call tree: `FLOWS_MAX_EXECUTED_STEPS`
(500), `FLOWS_RUN_OUTPUT_MAX_BYTES`, `FLOWS_RETRY_MAX_TOTAL_S` and the
root segment's `FLOWS_RUN_TIMEOUT_S` (a child's first segment gets only the
parent's remaining time). Each child counts against `FLOWS_RUNS_PER_DAY`
(200); each callee card against `FLOWS_MAX_PENDING_CARDS`. Not settings:
at most 20 GitHub items per read; the subflow republish cap (once per
5 minutes per run) and the closeout's audit backfill window (§4).

## 4. Limits (what this phase does not do)

- **Subflows**: one child at a time per caller (no parallel children); no
  call inside a `foreach`; the callee is a literal flow id (no dynamic
  callees); no owner-set flow variables; a child's `notify` messages stay
  on the child's run page (not copied to the parent); the assistant does
  not draft `subflow` steps; an approval-free callee still runs as its
  own task (no inline fast path).
- **Depth 3** counts event links and subflow links together: an
  event-triggered run at depth 2 can call one level, not two.
- **Drift is per pin**: every approved change below a caller needs the
  callers above it re-approved, bottom-up (re-approval fatigue is the
  price of fail-closed pins).
- **GitHub**: only *new* issues and pull requests fire (never an edit, a
  label, a comment, a close or a reopen); no bodies or comments are ever
  read; no notifications, no CI runs as a poll source, no webhooks, no
  conditional requests, no GitHub App auth, no GitHub write beyond
  `github_open_pr`. More than `perPage` (20) new items between two polls:
  the newest 20 fire, the rest are never seen. An item older than the
  baseline that slides into the window, or one with no usable creation
  time, is marked seen without firing (counted as `skipped_undated` in the
  `flow.poll` row).
- **Reconstructed pins**: both GitHub list tools are disabled until the
  reviewed version-3 commit (§2.3).
- **`flow.run_finished` backfill (closeout)**: a worker that dies between
  a run's terminal write and its audit row leaves the row missing, and a
  redelivery of the task does nothing (the run is already terminal). The
  tick records the row afterwards — marked `"backfilled": true` — for
  `succeeded` / `failed` runs that finished between 5 minutes and 1 day
  ago, at most 200 per tick. A row can therefore appear up to ~6 minutes
  late; a gap older than a day stays a gap. `cancelled` runs are never
  backfilled (an owner cancel of a queued or waiting run records
  `flow.run_cancelled`, not `flow.run_finished`).
- **Reaper vs. a slow worker (closeout)**: a run the stuck-run reaper
  ended `timeout` stays `timeout` even if its worker returns later; that
  worker's last steps may still have had their effects (as before), but the
  run's status, messages and its single `flow.run_finished` row are the
  reaper's.
- Everything else Phase 20 listed (`docs/runbooks/flows-channels-v2-1.md`
  §4) is unchanged; calendar reads are still not pollable.

## 5. Preflight rows added or extended in this phase

All read-only; none makes a network call (the GitHub probe is a separate,
owner-gated row).

| Row | PASS | WARN / FAIL |
|---|---|---|
| `flows_subflows` | "no subflow", or every caller's pins resolve recursively | FAIL: a caller's pin no longer resolves — "re-approve <root>; a callee or a callee's tool changed (deepest: flow:<id>)" — or its call tree is now a `loop_shape`, or the approved graph has a cycle / is deeper than 3; WARN: a callee turned off at any depth (`subflow_unavailable`), or a waiting parent whose child ended more than 5 min ago ("resume lost; the tick re-dispatches") |
| `connectors_github_polls` | "no GitHub poll trigger", or every GitHub poll flow's binding has both tools `ok` | FAIL: `GITHUB_MCP_URL` unset, or a tool's pin is `mismatch` / `missing` ("record the live schema in a reviewed commit", §2.3); WARN: `unchecked` or the binding is off ("owner step: enable/recheck the GitHub binding") |
| `flows_polls` (extended) | as in Phase 20 | WARN (new): a poll flow whose last outcome is `poll_rate_limited`, with its next allowed poll time ("rate-limited polls (the provider asked to wait)"); a deferred flow is not "late" before that time |
| `github_probe` (owner, `--github-probe`) | the probe read succeeded (outcome and count only) | WARN `owner step` without `FRIDAY_OWNER_PROBE=1`, a TTY and `yes` |

Fixes: `docs/runbooks/flows.md` §4.

## 6. Error codes

On a run (`docs/runbooks/flows.md` §5):

| Code | Where | Meaning / fix |
|---|---|---|
| `subflow_failed` | caller's step and run | the child failed; `steps.<id>.output.subflow_error_code` (and the error flow's `input.failed.subflow_error_code`) carry the **deepest** child's code, e.g. `read_refused` |
| `subflow_cancelled` | caller's step, run `cancelled` | the child was cancelled, or its card was rejected or expired |
| `subflow_unavailable` | caller's step | the callee is off, trashed or has no approved `subflow` version |
| `subflow_drift` | caller's step | (unattended) the callee's approved version no longer matches the caller's pin |
| `subflow_throttled` | caller's step | the daily run cap is reached |
| `subflow_cycle` / `subflow_too_deep` | save, approval, run | a cycle, or a chain past depth 3 (at run time: an event-started root already deep) |
| `subflow_invalid` / `subflow_not_callable` / `subflow_input_mismatch` / `subflow_in_loop` | save / approval | not a flow of this workspace; callee not approved, off or not `subflow`-triggered; an input the callee does not declare; inside a `foreach` |
| `allowlist_drift` | run | a callee anywhere below changed (§2.5 step 3) |
| `limit_exceeded` / `timeout` | any run of a tree | the tree's shared step budget or the root segment's remaining time ran out |

On a poll (`flow.poll`, the flow page): `poll_rate_limited` (GitHub's rate
limit text or an HTTP 429 from the provider: deferred
`FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES`, not a failure), `poll_shape` (the
read returned no list structure), and the Phase 20 outcomes. A `read` step
that meets a rate limit is `read_refused` and never retried. GitHub read
refusals (closed codes inside `read_refused`, in the `connector.read`
row): `out_of_scope` (repository not registered), `not_available` (the
tool's pin is `mismatch` / `unchecked` or the binding is off, §2.3).

## 7. Go / no-go (owner)

Over **two weeks** on your install, with the heartbeat enabled:

1. At least one subflow call tree ran unattended from approved versions,
   and at least one callee's **own** card was decided by you on the web.
2. Zero effects outside each run's own approved allowlist: every
   `connector.read` row with a `flowrun:` request id names a tool in
   **that** run's allowlist (a child's reads under the child's id).
3. Zero `allowlist_drift` you did not cause by re-approving a callee.
4. Zero cards decided by anything but you.
5. At least one GitHub poll flow started a run on a new issue or pull
   request (counts only after the version-3 pin commit, §2.3).
6. `poll_rate_limited` at most occasionally (`flows_polls`).
7. Zero issue or PR text in a notice, an audit row or a log line.
8. `flows_subflows` and `connectors_github_polls` PASS in `make preflight`.

| Period | Subflow trees run / callee cards decided | Out-of-allowlist effects | Unexpected drift | Cards not decided by you | GitHub poll runs | `poll_rate_limited` count | Issue/PR text leaked | Preflight rows | Result |
|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | |

The PAT change, the sidecar rebuild, the pin check, the probe and the
version-3 schema commit's review remain your steps.

## 8. Residual risks (ADR-025, Consequences)

- **Untrusted text steers *when*, never *what*.** An issue or PR title on a
  repository others can write to, a callee's output or a mapped input can
  make an approved flow run (one run per poll, the daily cap), change
  `when` conditions (and so whether a pinned callee is called, bounded by
  the subflow-step cap, depth 3 and the shared step budget) and change the
  text an `llm` step sees (fenced) or a card proposes (you read it). It
  cannot choose the callee, add an effect, widen a repository or any
  scope/destination field, decide a card, repeat a write, loop through
  subflows, reach another workspace or see the PAT.
- **Re-approval fatigue**: every callee change drifts its callers; the
  folded review, the flow page warning and `flows_subflows` list them.
- **One card per call**: a busy root calling a card-making callee yields
  one card per run (bounded by `FLOWS_MAX_PENDING_CARDS`).
- **Rate-limit text is a heuristic** (GitHub's English messages and the
  GraphQL `RATE_LIMITED` type): a false positive waits an hour, a false
  negative is an ordinary `read_refused` failure — safe both ways. Server
  text is inspected in memory only, never stored. Whoever can make the
  provider answer with rate-limit text can make a poll wait an hour
  (ADR-025, threat model); nothing more.
- **Reconstructed schemas** until the version-3 commit (§2.3).
- **Spam and bursts**: a spammed public repository costs one run per poll
  and whatever model budget the flow spends; a burst beyond 20 is partly
  missed.
- **The ADR-024 card-sweep loop** between independent flows is unchanged
  (`docs/runbooks/flows-channels-v2-1.md` §7); a callee may now sit on
  either side of it, under the same caps. The loop a subflow alone would
  add is refused (`loop_shape` over the call graph, `self_card` up the
  parent chain).
- **Late or backfilled audit rows** (§4): `flow.run_finished` may be up to
  ~6 minutes late after a worker crash, and is missing if the gap is
  older than a day.

## 9. Test evidence (CI, no network)

- `backend/ops/tests/test_subflows_github_e2e.py` (run three times in a row
  at closeout, all green; the `connect` guard and the proactive Celery
  publish guard on, zero `proactive.unattended_denied` in every test):
  a scheduled root → callee → grandchild returning the grandchild's output,
  sharing one executed-step budget (and failing `limit_exceeded` where it
  runs out), refusing a fourth link at save and a depth-4 call at run
  time; a `github_issues` poll that baselines, then one run on a new issue
  whose callee reads through a reader grandchild, summarises with an `llm`
  step that sees the title inside the data fence and never the body (one
  `ModelUsage` row) and stalls the parent on its own `channel_send` card —
  approved on the web, one mail sent, the parent resumed to its `notify`
  (one `flows.notified` key, the flow name only); a second issue whose
  grandchild read fails, ending the root `subflow_failed` and firing the
  root's error flow exactly once with `subflow_error_code`; GitHub's
  rate-limit text deferring the poll an hour (`flows_polls` WARN); a
  changed grandchild blocking the root (`allowlist_drift`,
  `flows_subflows` FAIL naming it) until the child, then the root, is
  re-approved.
- Closeout minors: `backend/flows/tests/test_closeout_minors.py`.
- Per branch: `flows/tests/test_subflows.py`, `test_subflow_runtime.py`,
  `test_poll_rate_limits.py`, `test_poll_created_field.py`;
  `connectors/tests/test_github_lists.py`, `test_github.py`,
  `test_flow_reads.py`; `ops/tests/test_github_polls_e2e.py`,
  `test_preflight_github_polls.py`, `test_preflight_subflows.py`;
  frontend `flows-components.test.tsx`, `flows-routes.test.ts`.

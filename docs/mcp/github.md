# `github` connector — GitHub (official `github-mcp-server`)

## Summary
- **Manifest:** `backend/connectors/manifests/github.py`, version 2 (Phase 21 D7: `github_issues`, `github_pull_requests`)
- **Kind:** `mcp` — stdio server behind the Friday stdio↔HTTP bridge, in its
  own sidecar (brief D1/D7, Step-0 spike)
- **Status:** active
- **Data class:** `firm`; a call naming a `sensitive` `HarnessRepo` is
  `personal` for that call (web only, personal-data providers only, marks
  the conversation `private` + `personal_data`) — `connectors.github.classify`
- **Workspace types:** personal and company (the scope check limits each
  workspace to its own registered repositories)
- **Read channels:** web, cli (never telegram or openai; `personal` calls web only)

## Source and maintenance
- Upstream: `github/github-mcp-server` (official, GitHub; MIT). Actively
  maintained; tool names/schemas change across minor releases (e.g. the
  workflow-run tools were consolidated into `actions_list`/`actions_get`,
  `perPage` added in v1.12.0) — hence the pins.
- Image: `ghcr.io/github/github-mcp-server:v1.12.2@sha256:508a0857ec762b1ab1cece29193345b501fab1dd9d1228a7b617062954cecac6`
  (`MANIFEST.sidecar_image`). The binary is copied into the bridge image
  (`backend/connectors/docker/Dockerfile.github`); bumping the digest is a
  reviewed commit that re-records every schema pin below.
- The server's HTTP mode takes the PAT from each request's `Authorization`
  header — Friday would hold the token, which D1 forbids — so it runs in
  **stdio mode**; GitHub's hosted endpoint is not used (its tool limits are
  client-sent headers).
- MCP protocol version: recorded per binding in `last_health` on each pin check.

## Tools
| Friday name | Server tool | Kind | Schema pin (sha256) | Scope check | Gate / user-invocable | work_log |
|---|---|---|---|---|---|---|
| `github_pr_status` | `pull_request_read` (`method` ∈ `get`, `get_status`, `get_check_runs`) | read | `3ae9d2e56991de3df6adef7492f2c64088f871df10e3a3a2ef741c42e65974d5` | owner/repo → workspace `HarnessRepo` | — | — |
| `github_ci_status` | `actions_list` (`method` = `list_workflow_runs`) | read | `ad9af0e02784afe169f4b9f507dd365a4a72a1238f2e7123396ec7d47a15b441` | same | — | — |
| `github_branch_head` | `get_commit` (`include_diff` forced false) | read | `fd744e8ba4cd547352955d0f8c58ea1f136d4cd765516ad19a5c899440c11091` | same | — | — |
| `github_issues` | `list_issues` (GraphQL-backed; `orderBy=CREATED_AT`, `direction=DESC` fixed by Friday; `state` ∈ `OPEN`, `CLOSED`; ≤ 5 `labels`; `perPage` 1–20) | read, **pollable** (Phase 21) | `b2995d6ab56cce48114c2ff8cb0af54bfa45d8aa035551915e474ba7128e9ace` (reconstructed) | same | — | — |
| `github_pull_requests` | `list_pull_requests` (REST-backed; `sort=created`, `direction=desc` fixed by Friday; `state` ∈ `open`, `closed`, `all`; optional `base`; `perPage` 1–20) | read, **pollable** (Phase 21) | `d8bc0071b50e5e120cf0e9c2e6af491022efa6e84280e4436b186a8e3b32ae7b` (reconstructed) | same | — | — |
| `github_open_pr` | `create_pull_request` | write | `b40cba45097ff0ed7171b16adfff2053e530a3652fbd8cd1664bd8f2c031ba6f` | same | `github_open_pr` / **no** (system-created by the harness from a `succeeded` job) | yes |

**Flow reads (Phase 15 D1, ADR-019).** Every GitHub read above (`github_pr_status` and the other reads built by `_read`) carries `flow_read=True`:
an owner-approved flow version may run it unattended over the `flow`
channel, and only inside that version's allowlist. Every argument is a
scope field there (fail closed), so the flow names each one literally;
the read pipeline, scope check, per-call class and `connector.read` audit
(channel `flow`) are unchanged. No write is ever a flow read.

**Issue and pull-request lists (Phase 21 D7, ADR-025 decisions 4-5).**
`github_issues` and `github_pull_requests` are the only GitHub reads with a
Friday-owned **reducer** (`ToolPolicy.reduce`, `connectors.github.
reduce_issues` / `reduce_pull_requests`): on every channel (not the
Friday-internal `as_data` path) the server's JSON-in-text answer is
replaced by a closed projection — `number`, a cleaned `title` (≤ 120
characters; control, format/bidi and separator characters removed, NFC,
whitespace collapsed), `state`, `author` login, ≤ 3 cleaned `labels`,
`created_at` / `updated_at` (strict ISO-8601, else `""`), `comments`, and
for PRs `draft`, `base`, `head`. **No body, no URL, no avatar, no email**
ever leaves the reducer; a pull request a REST-shaped issue list includes is
dropped; an unknown answer shape reduces to nothing (a poll ends
`poll_shape`). The reduced `{"items": [...], "count": n}` always fits
`CONNECTOR_RESULT_MAX_CHARS` for 20 items (titles cut to 60, then labels
dropped; two last-resort cuts — titles to 30, branch names dropped — are
never needed with ordinary titles), so a poll is never `poll_truncated`.
A chat turn sees the reduced JSON only; a flow read gets it as
`steps.<id>.data`. Both are poll sources (`PollItems(list_path="items",
key="number", max_items=20, limit_arg="perPage",
created_field="created_at")`) **only because** their pinned schemas can
express newest-created-first order and Friday always sends it
(`NEWEST_FIRST`; `list_poll_items` returns no `poll_items` for a schema that
cannot — a pin update that loses the ordering makes the read non-pollable).
An item fires when it first becomes visible in the newest-`perPage` window
and its number is unseen; an unseen item created before the poll's baseline
(minus `FLOWS_POLL_CREATED_SKEW_S`) or with no usable creation time is
marked seen without firing. Their **error classifier**
(`ToolPolicy.classify_error`, `connectors.github.classify_error`) maps an
`isError` answer containing GitHub's own rate-limit texts ("rate limit
exceeded", GraphQL's "rate limit already exceeded", "secondary rate
limit", "abuse detection mechanism", case-insensitive; or the GraphQL
error type `RATE_LIMITED` as a whole token; never a bare `429`) to
`rate_limited`, anything else to
`tool_error`; the text is inspected in memory only — never stored, logged
or returned. A rate-limited poll ends `poll_rate_limited` and waits
`FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` (60). GitHub's HTTP status,
`Retry-After` and `X-RateLimit-*` headers never reach Friday (the server
makes the HTTP call), and conditional requests (`ETag`) are not possible
through the server.

**Pin provenance.** The pinned `inputSchema`s (`SERVER_SCHEMAS` in the
manifest) were written for v1.12.2 in branch 5 without a live server (no
real GitHub in tests). The first pin check against the real sidecar is
authoritative: any tool whose live schema differs is disabled
(`mismatch`, `connector.pin_mismatch` audit) until a reviewed commit
records the live schema — fail closed, never silently accepted. First-run
step: enable the binding, read the binding's pin report, and if needed
update `SERVER_SCHEMAS` from the sidecar's `tools/list`.

The `list_issues` and `list_pull_requests` schemas (manifest version 2,
Phase 21) are this repo's **reconstruction** for v1.12.2 (GraphQL-shaped
`list_issues`, REST-shaped `list_pull_requests`); they will very likely
differ in detail from the live server. A `mismatch` is sticky **per
manifest version** (`connectors.services._sticky_disabled`), so the
follow-up commit that records the live schemas must also adjust the
serializers/reducer fixtures and bump `MANIFEST.version` to **3** — until
then both tools stay disabled (fail closed; preflight
`connectors_github_polls` FAILs). Re-check the ordering properties then
(`newest_first_problems`): if the live schema cannot ask for
newest-created-first order, that tool ships without `poll_items`.

`github_open_pr` specifics: `reviewers` is always `[]` and
`maintainer_can_modify` always `false` (the serializer refuses anything
else; both shown in the dialog as fixed rows). The payload snapshots repo,
`head = branch_name`, `base = repo_default_branch`, an owner-editable title,
a Friday-authored body (goal, the diff summary **labelled model-written**,
test result, review verdict) and, as `context` (never sent),
`head_sha = produced_commit_sha` plus the opaque
`origin_ref = harness_implementation_job:<id>`. After the claim and before
the one send the task re-reads the head of `head` (`get_commit`); unless it
equals `head_sha` the execution ends `failed`/`head_moved` and nothing is
sent.

Tools the server offers that are deliberately NOT listed (and why):
`merge_pull_request`, `update_pull_request*`, `create_or_update_file`,
`push_files`, `delete_file`, `create_branch`, `create_repository`, fork,
issue and comment mutations, `run_workflow`/`rerun_*`/`cancel_*` workflow
triggers — every mutation except opening a PR (R6: the PAT could merge via
REST; the tool is unreachable); issue writes (comment, label, close) stay
out in Phase 21 too (read-only poll sources). `list_notifications` stays
out: it needs a classic PAT with the `notifications` scope, i.e. a token
wider than the registered repositories. `actions_get`, `list_branches` and
`list_commits` (named in the Step-0 spike) are not listed — no Friday
surface needs them yet; adding one is a new `ToolPolicy`, pin and twin row
(`list_pull_requests` was listed in Phase 21 as `github_pull_requests`).
Issue and PR bodies and comments are never read (the reducer drops them).
Diffs, files and comments (`pull_request_read` methods `get_diff`, `get_files`, `get_*comments`, `get_reviews`) are refused
by the argument serializer: attacker-authored text with no Friday use.

Server-side ceiling: the sidecar starts
`github-mcp-server stdio --tools=pull_request_read,actions_list,get_commit,create_pull_request,list_issues,list_pull_requests`
and the bridge's `BRIDGE_ALLOWED_TOOLS` repeats the list, so unlisted tools
are not even registered (not `--read-only`, which would drop
`create_pull_request`). A server that lists them anyway is still ignored by
the manifest (tested).

## Credentials
- Sidecar only: `GITHUB_PERSONAL_ACCESS_TOKEN` (from `deploy/docker/.env`,
  passed to the child via `BRIDGE_ENV_PASSTHROUGH`). Friday-side: only the
  URL `GITHUB_MCP_URL` (e.g. `http://github-mcp:8080/mcp`).
- Fine-grained PAT, **only** the `HarnessRepo`-registered repositories:
  `contents: read`, `pull_requests: write`, `actions: read`,
  `metadata: read`, and (Phase 21, for `github_issues`) `issues: read`
  — an owner step; still registered repositories only. 90-day expiry;
  rotate by replacing the env value and restarting the sidecar. Branch protection on the default branch is
  recommended (R6).
- Never in Postgres, a payload, an audit row or a log line.

## Sandbox and network
- Inherits `x-connector-sidecar` (read-only rootfs, `cap_drop: ALL`,
  `no-new-privileges`, no published ports, tmpfs `/tmp`); joins
  `connectors` (internal) and `connectors-egress` (it must reach
  `api.github.com`).
- stdio bridge: `BRIDGE_ALLOWED_TOOLS` as above; `BRIDGE_ENV_PASSTHROUGH=GITHUB_PERSONAL_ACCESS_TOKEN`.

## Outbound data
- Friday sends only the validated arguments: owner/repo (always a
  registered repo), PR number, branch name or SHA, the list filters
  (`state`, `labels`, `base`, `perPage` and Friday's fixed ordering
  values), and for the one write
  the PR title/body (the job's goal, model-written diff summary, test and
  review lines). Goes to GitHub under the owner's PAT.
- A `sensitive` repo's reads are `personal`: never sent to a provider that
  is not `personal_data_allowed`.

## Prompt-injection surface
- PR titles, commit messages, workflow names are attacker-reachable text
  (anyone who can push or open a PR). Chat reads are fenced
  (`<connector_result source="github">`), stripped and bounded (D4).
  Friday-internal reads (harness PR panel, deploy snapshot) parse JSON into
  bounded fields and never reach a prompt; the deploy snapshot's commit
  title is shown labelled as repo text.
- Phase 21: anyone who can open an issue or a PR on a public repository
  controls its title, labels and author name, and can make an approved
  poll flow run (at most one run per poll, ≤ 20 items, ≥ 5 minutes apart,
  `FLOWS_RUNS_PER_DAY`). The reducer cleans and bounds that text; the poll
  scrubs it again; it reaches a flow only as `input.items` (derived — never
  a scope or destination field), fenced `<flow_data>` in an `llm` step,
  plain text in `notify`, never a notice label, an audit row or a log line.
  An item that says "approve the card" or carries a fake `</flow_data>`
  changes nothing (tests: `ops/tests/test_github_polls_e2e.py`). Provoking
  rate-limit text can make a poll wait an hour (freshness, not safety).

## Logging
- `connector.read` for every read, including the harness panel's CI read
  and the deploy snapshot's commit/CI reads (actor, channel, args sha256,
  size, outcome, `data_class` when the call is classified).
- `connector.write.{succeeded,failed,unknown_outcome}` for `github_open_pr`
  (`error_type` `head_moved` when the head moved), `connector.pin_mismatch`,
  `harness.pull_request.requested`, and the approval's own audit trail.
- Phase 21: `connector.read` rows for `github_issues` /
  `github_pull_requests` (outcome `rate_limited` is new for GitHub); a
  poll's read carries request id `flowpoll:<flow id>`; `flow.poll` rows
  carry closed outcome codes and counts (`skipped_undated`) only. The
  `get_commit` head check `github_open_pr` makes before its send is a write
  precondition, not a read: it has no `connector.read` row of its own and
  is recorded only through the write's terminal `connector.write.*` row
  (its `error_type`).

## Review
- Branch 5 implementation, 2026-09-28; independent Sonnet 5 review pending
  (merge gate). Re-review triggers: image digest bump, any pin change, a new
  tool, PAT scope change.
- Phase 21 branch 3 (`feat/p21-github-polls`, 2026-12-11): two new reads
  and the reducer/error-classifier hooks (manifest version 2), reviewed by
  an independent Sonnet reviewer before merge. Expected follow-up after the
  owner's first pin check: the live `list_issues` / `list_pull_requests`
  schemas recorded in a reviewed commit with manifest version 3.

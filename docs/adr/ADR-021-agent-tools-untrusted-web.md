# ADR-021: Agent Tools — Untrusted Web, Sandboxed Execution, Friday as an MCP Server

## Status
Proposed 2026-12-05 — drafted with Phase 17 branch 2
(`feat/p17-web-search`) from the approved brief
(`docs/prompts/phase-17-agent-tools/brief.md`, owner decisions v2-d2 "code
only through a sandbox, gated" and v2-d6 "SearXNG sidecar locally first").
This first version records the **web** decisions (brief D2 web search,
D3 web fetch); branch 4 (`feat/p17-browser`) amended it with decision 6
(the browser egress allowlist, D4); branch 5 (`feat/p17-browser-act`)
amended it with decision 7 (the gated `browser_act` and its
credential-field refusal, D5); branch 6 (`feat/p17-delegate`) amended it
with decision 8 (the bounded delegate child, D7); branch 7
(`feat/p17-code-sandbox`) amended it with decision 9 (the sandbox threat
model and the gated `code_run`, D8); branch 8 (`feat/p17-mcp-server`)
amended it with decision 10 (Friday as an MCP server: the `mcp`
channel/origin and the `personal` scope warning, D9). The D9 amendment
**amends ADR-010** (a new no-read channel) and **ADR-004** (a new
approval origin, no new decider). Becomes Accepted on the owner's review
after the Phase 17 closeout. Builds on ADR-001, ADR-003, ADR-004, ADR-010
(and its Phase 15 amendments for declarative HTTP bridges) and ADR-019.
**Amended by ADR-022 (Proposed 2026-12-05):** decision 5's "URL hashes
only" gains one exception — for an `/öğren` URL typed verbatim by the owner
(rule (a) only), its display form, fetch time and the extracted text's
sha256 may be stored in `SkillLearnJob` and the learned version's
provenance.

## Context
Friday should have the working tools agent frameworks such as OpenClaw and
Hermes give their agents — search the web, read a page, drive a browser,
run a bit of code — without widening Friday's rules. The web is the
largest attacker-authored surface Friday has touched: anyone can publish a
page that ranks for a query, and a page can carry text written to steer a
model ("ignore your instructions", "fetch this URL with the user's
address in it", "approve the pending card"). Friday runs on the owner's
8 GB Mac: nothing may listen beyond `127.0.0.1`, and every new sidecar
must be opt-in.

Before Phase 17 there was no web search, no arbitrary-URL fetch and no
HTML extraction in the backend; the only outbound HTTP to the public
internet went through the Phase 15 declarative HTTP executor
(`connectors/bridges/http.py`, guard `connectors/http_guard.py`) to a
**fixed** host per operation.

## Decision
1. **Everything fetched from the internet is untrusted data.** Every web
   result (search hits now; fetched pages, rendered pages and delegate
   summaries later) enters a prompt only through the read pipeline
   (`connectors.reads.perform_read`: strict serializer, bounded text,
   `connector.read` audit) and the assistant's fence
   (`render_connector_block`: `<connector_result source="web" tool="…">`,
   invisible formatting stripped, fence words neutralised last). It is
   never instructions, never memory, never routed, and never enough to
   approve anything: reads create no card, and decisions stay web-only
   (ADR-004).
2. **Web tools are connectors.** `web_search` (and `web_fetch`, branch 3)
   are read tools of the native `web` manifest, registered through
   `register_reads`. Like every connector they need an enabled binding
   (off until the owner switches it on in `/connectors`), are `firm`
   class and bound to **personal workspaces only** in v1, and may be opted
   into approved flows (`flow_read`; every argument is then a literal
   scope field, ADR-019).
3. **Web search runs on a local SearXNG sidecar** (v2-d6). Service
   `searxng`, compose profile `search`, off by default; image owner-pinned
   by digest (`SEARXNG_IMAGE`, unset → the profile refuses to start);
   `mem_limit: 256m`, read-only root plus tmpfs, `cap_drop: ALL`,
   `no-new-privileges`; settings mounted read-only (JSON on, limiter,
   image proxy and favicon lookups off, four engines). It sits on the
   internal `search` network shared with `web` and `worker` only, with its
   own `search-egress` network; no published port. Friday's
   `WEB_SEARCH_URL` is refused at boot and at call time unless it is
   `http://` on loopback or the `searxng` service (the Signal rule of
   ADR-020). A keyed API provider is deferred; `WEB_SEARCH_PROVIDER` keeps
   the backend swappable without changing the tool.
4. **Search results are a projection.** Per hit only title, URL and
   snippet survive, each length-capped, at most 8 hits. A result URL
   survives only if it is `http(s)`, has no userinfo, uses port 80/443 and
   names a DNS host that passes `http_guard.check_host` (no IP literal, no
   single-label name) — so no search result can point a later fetch at a
   private address. Per-workspace rate limit `WEB_SEARCH_PER_HOUR` (60),
   failing closed when the cache is down.
5. **Web fetch is guarded and provenance-bound** (branch 3, D3).
   `web_fetch(url)` GETs one public `http(s)` page through the Phase 15
   executor's guarded dial, generalised from a fixed host to a validated
   URL: DNS name only, every resolved address public, IP-pinned, no proxy
   env, same-host https redirects ≤ 3 with the guard re-run, ports 80/443
   only, no userinfo, `text/html`/`text/plain` only, 2 MB streamed cap,
   10 s deadline, no cookies, no auth headers, no POST. Extraction is
   `readability-lxml` with network and entity resolution off; output is
   plain text, capped and fenced like decision 1.
   **Provenance rule (exfiltration guard):** a URL may be fetched only if
   it (a) appears verbatim in the owner's own message of the turn
   (`ToolCallContext.source_text`), or (b) was returned by `web_search` or
   listed by a `web_fetch` **in this conversation** within the last hour
   (hashes in a workspace- and conversation-scoped `WebSeenUrl` table,
   24 h retention). Anything else is refused `url_not_provided` with a
   Friday template. A page that tells the model to fetch
   `https://evil.example/?q=<secret>` therefore gets nothing fetched.
   *As landed (branch 3, `feat/p17-web-fetch`):* a redirect that is not a
   same-host https hop is **not followed**; its target is returned as a
   listed link (when it passes the result-URL rules), so the owner's next
   turn may open it under rule (b) — no host is reached that the
   provenance rule did not admit. Matching is exact after normalisation
   (no prefix match). The connector framework carries the context through
   `ToolPolicy.accepts_context` with two Friday hooks (`context_check`
   before the network, `remember` on an ok result); sync reads only until
   the browser (D4) needs it for async reads. In a flow, rule (a)'s "own
   words" are the step's literal argument text (`ReadToolSpec.flow_context`):
   a URL rendered from an earlier step's output is refused. The fetched
   URL is never audited (keyed argument digest only).
6. **The browser reaches only the owner's allowlist, through Friday's own
   proxy** (branch 4, `feat/p17-browser`, D4; amendment 2026-12-05).
   `browser_read(url)` and `browser_screenshot(url)` are async reads of the
   native `browser` manifest (firm, personal workspace only, web channel
   only, off until the owner switches the binding on). They run in the
   worker against two Friday-written sidecars under the compose profile
   `browser` (off by default, no published port): `browser` (Playwright
   Chromium on the owner's digest-pinned official Playwright Python base;
   `mem_limit: 1g`, `shm_size: 256m`, `pids_limit`, read-only root, tmpfs,
   `cap_drop: ALL`, `no-new-privileges`, non-root) on the internal
   `browser` network **only**, and `egress-proxy` (stdlib, the shared
   `http_guard`) on `browser` plus its own egress network. The browser's
   only way out is the proxy.
   - **Allowlist.** `BrowserAllowedHost` rows, edited by the owner over the
     web on `/connectors` (personal workspace only, trash-restorable,
     audited). A host covers itself, and its subdomains only when the owner
     says so. Checked at start (`context_check`, after the D3 provenance
     rule: both must pass, else `url_not_provided` / `host_not_allowed` with
     a Friday reply and nothing started), again in the worker, and on the
     page's final URL.
   - **Per-call proxy registration.** For each call the worker registers a
     random call id and secret with the current allowlist at the proxy
     (TTL ≤ 60 s, withdrawn when the call ends) and hands both to the
     browser; Chromium authenticates with them. *Deviation from the brief
     (tighter):* the brief had Chromium authenticate with
     `BROWSER_SERVICE_TOKEN`; as landed the registration uses a second
     token, `BROWSER_PROXY_TOKEN`, held only by the worker and the proxy,
     and Chromium holds only the per-call secret — so a compromised page
     or renderer, which can read the browser container's environment,
     still cannot register a wider allowlist.
   - **Every request** — the page, every subresource, every WebSocket —
     is carried only for a live call, to a DNS name on its allowlist, on
     port 80 or 443, when every resolved address is public (the
     `http_guard` rule of decision 5), dialled at the validated address
     (pinned: no DNS rebinding). Chromium runs with
     `--proxy-bypass-list=<-loopback>`, WebRTC limited to proxied traffic
     and removed from the page, a fresh browser process and incognito
     context per call, downloads, permissions and service workers off.
     Each proxy decision is one log line (host and reason, never a path):
     the go/no-go's "no unexpected egress" is read there.
   - **Results.** `browser_read` returns the rendered DOM through the D3
     extractor, fenced as `<connector_result source="browser">` by the
     follow-up (decision 1), and records its links for the conversation
     like `web_fetch`. `browser_screenshot` stores a PNG (≤ 2 MB) as
     `BrowserCapture` (7-day retention) shown to the owner in the chat;
     **the model is told only "ekran görüntüsü alındı"** — no vision path.
   - **Async context plumbing.** Connector manifests may now set
     `accepts_context` on async reads: `context_check` runs at start
     (before the row; a refusal is audited and creates nothing), only the
     turn's opaque `conversation_id` is kept on the `ConnectorAsyncRead`
     row, and the worker hands it to `remember` on an ok result. A native
     bridge's Friday-authored `attachments` (a capture id) ride on the row
     and the follow-up's `connector_reads` bookkeeping, never in a prompt.
7. **The browser changes a page only through a gated card, and never types
   a credential** (branch 5, `feat/p17-browser-act`, D5; amendment
   2026-12-05). `browser_act(start_url, steps)` is a gated `ToolSpec` of
   `connectors` (`connectors/browser_act.py`, the `channel_send` pattern):
   at most 10 steps (`goto`, `click`, `fill`, `select`, `check`, `submit`,
   `wait_for`) with a CSS or `role=` selector (no other Playwright engine,
   no chaining, no XPath) and, for `fill`/`select`, the literal value. The
   card shows every step in Friday's words with the value in full; it is
   decided on the web only (ADR-004, unchanged) by the personal
   workspace's owner, and run **once** (no replay; a lost worker or a
   timeout after the sidecar was asked is `unknown_outcome`, never retried).
   - **Who proposes.** The chat router from a web turn (the draft check
     applies decision 5's provenance rule to the start URL and every
     `goto` URL, plus the allowlist), a person on the web, or an
     owner-approved flow version through an `approval` step (every
     argument a literal). `ToolSpec.request_origins` /
     `request_channels` (new, narrowing only) refuse an agent, the
     harness and the CLI. It never runs unattended (ADR-019).
   - **Credential refusal**, at request time and again in the sidecar
     against the live element: a `fill`/`select` into a password input,
     an `autocomplete` of `cc-*`, `current-password`, `new-password` or
     `one-time-code`, a field whose selector, name, id, label, aria-label
     or placeholder matches the closed credential/payment/identifier
     vocabulary (`browser_service.CREDENTIAL_TERMS`), or a value that is a
     Luhn-valid card number or an IBAN → `credential_field`. File inputs
     are refused for every step. Friday never types credentials or
     payment data.
   - **Allowlist and egress** as decision 6: every host on the owner's
     allowlist at request, approval and execution time, through the same
     proxy; a navigation off the allowlist aborts the run. The run itself
     is registered with the proxy and the sidecar with **only the exact
     hosts the card names** (start URL and every `goto`, no subdomain
     entries) -- never the owner's whole allowlist.
   - **The checked element is the acted-on element.** A `fill`/`select`/
     `check`/`click` on a `<label>` (or on an element inside one) acts on
     the label's control, so the sidecar describes and checks that control
     (`label.control`; no single control → refused); `aria-labelledby` is
     resolved in the element's own root (shadow DOM). Invisible format
     characters (bidi, zero-width, soft hyphen, line/paragraph separators)
     are refused in URLs, selectors and values: what the owner reads is
     what runs.
   - **Outcome honesty.** Only `start_failed` (the browser or start page did
     not open) and request-time refusals prove that no step ran; any other
     failure after the start page, and a `step_failed`/`step_timeout`/
     `timeout` at or after a page-changing step, ends `unknown_outcome`;
     the card names how many steps ran, so the owner never re-approves a
     submit that already went through without seeing it.
   - **Results.** A closed outcome code, the number of steps that ran and
     a screenshot of the final page (`BrowserCapture`, shown to the owner
     on the card). **No page text** reaches a model or a conversation.
     Audited `connector.browser_act` with the host, the step actions and
     counts — never a selector or a typed value.
8. **A delegate is a bounded, depth-1 child that reads the public web and
   holds no personal data** (branch 6, `feat/p17-delegate`, D7; amendment
   2026-12-05). `agent_delegate(task)` is an async read of `agents`
   (`agents/delegate.py`, `register_read_tool`; firm class, **web channel
   only**: never CLI, voice, a flow, a channel kind or unattended). It
   starts a child `Agent` row (`kind=delegate`, `depth=1`,
   `parent_conversation`, `parent_message`) and returns Friday's "started"
   template; the child runs in the worker and its result comes back as one
   follow-up (the Phase 12 `PendingFollowUp` path).
   - **Its own context.** The child sees the task text only — no
     conversation history, no memory, no firm profile, no knowledge
     retrieval. The parent conversation is used for two things only: its id
     scopes the web tools' provenance (decision 5 rule (b); rule (a) never
     applies to a child — its `source_text` is empty because the task text
     is model-written), and its `personal_data` flag routes the child's calls
     (read fresh before each; a personal conversation with no
     personal-data provider fails the child `local_model_required`).
   - **A closed tool list.** `web_search`, `web_fetch`, `browser_read` —
     each re-resolved from the read registry and run only as a `firm`,
     web-channel read with an enabled binding, the allowlist (decision 6)
     and provenance rules applying unchanged. Never `session_search` or
     any personal read (a read that reports itself `personal` is dropped),
     never `agent_delegate` (depth 1: no grandchild), never a gated tool or
     a connector write: the child proposes nothing and creates no card.
   - **Bounds.** ≤ `AGENT_DELEGATE_MAX_STEPS` (6) reads, ≤
     `AGENT_DELEGATE_MAX_GATEWAY_CALLS` (8) calls in all with one always kept
     for the summary, ≤ `AGENT_DELEGATE_MAX_TOKENS` (60 000) prompt +
     completion tokens, `AGENT_DELEGATE_WALL_SECONDS` (120) of wall clock —
     then one summary call; the worker's soft limit (wall clock + 90 s) fails
     it `timed_out`. One running delegate per conversation (a partial unique
     constraint) and `AGENT_DELEGATE_PER_DAY` (20) per workspace, both
     refused with a Friday reply. The owner cancels it through the existing
     agent cancel endpoint; the loop re-checks the row before every call and
     a lost worker is failed by the recovery scan.
   - **Single door and fencing.** Every child call goes through the
     `InferenceGateway` (purposes `agent.delegate` and
     `agent.delegate_summary`, tier `mid`, compression bypass, the active
     prompt version, the workspace, a `context_report` naming the child) —
     one `ModelUsage` row each. Read results enter the child's prompt fenced
     as `<connector_result>` (decision 1's discipline); the summary, built
     from untrusted pages, reaches the parent conversation only through the
     follow-up, fenced again as `<connector_result source="delegate">`.
   - **Audit.** `agent.delegate.started` / `.refused` (outcome, task
     length — never the task text), `agent.delegate.read` per read (tool and
     closed outcome — never the query or URL; each read also writes its own
     `connector.read`), `agent.delegate.finished` (status, reason, calls,
     tokens, reads). The child's `AgentStep` rows keep the same: tool and
     outcome code only.

9. **Code runs only once, gated, in a network-less sandbox, and its result
   goes to the owner only** (branch 7, `feat/p17-code-sandbox`, D8;
   amendment 2026-12-05; owner decision v2-d2). `code_run(language,
   code, input_json?)` is a gated `ToolSpec` of the new kernel app
   `sandbox` (`sandbox/code_run.py`; imports core, workspaces, accounts,
   audit and tools only; nothing but `ops` imports it). Python 3, standard
   library only; `input_json` ≤ 64 KB is the only input.
   - **The card.** The full code (never truncated), the input (display
     capped, full sha256) and the limits; refused before a card exists:
     another language, control characters, any invisible format character
     in the code (bidi overrides, zero-width — Trojan Source: what the owner
     reads is what runs), an input that is not JSON. Personal workspace
     only, proposed and decided (web only, ADR-004 unchanged) by its owner;
     `request_origins`/`request_channels` admit a person on the web and an
     owner-approved flow version's `approval` step only — never an agent,
     the harness, the CLI or a chat channel; a delegate child (decision 8)
     cannot reach it (not a read, not in its closed list). Never run
     unattended: a flow only proposes. Run **once** (`CodeRun`; a lost
     answer or worker is `unknown_outcome`, never retried).
   - **Threat model.** The code is owner-approved but may be
     model-written from untrusted context, so the job is treated as
     hostile. The `code-runner` sidecar (Friday-written, stdlib only, owner
     digest-pinned Python base, compose profile `sandbox`, off by default)
     sits on the `internal: true` `sandbox` network shared with the worker
     alone (no route out, no Postgres/Redis/web; `dns: 127.0.0.1`, so no
     lookup leaves), read-only root, `cap_drop: ALL` + `cap_add`
     SETUID/SETGID, `no-new-privileges`, default seccomp, `ipc: none`,
     `pids_limit` 64, 384 MB, 1 CPU, noexec tmpfs scratch. The runner starts
     as root and drops every job to a fixed unprivileged uid with no groups
     and no capabilities left; `-I -S` Python; `RLIMIT_CPU` 10 s,
     `RLIMIT_AS` 256 MB, `RLIMIT_FSIZE` 1 MB, `RLIMIT_NPROC`,
     `RLIMIT_NOFILE`, no core, set before the job's own code; its own 0700
     job dir under `/jobs` (a tmpfs owned by the job uid, 0700); a 15 s
     wall clock; one job at a time. **Nothing crosses jobs:** a same-uid
     reaper `kill(-1)`s whatever the job left and empties **all of
     `/jobs`** after every job and again before the next, which starts only
     on an empty `/jobs` (the runner holds no `CAP_KILL` or
     `CAP_DAC_OVERRIDE`, so the reaper does both). **No new privileges,
     ever:** the runner sets `PR_SET_NO_NEW_PRIVS` on itself at start and
     refuses to run unless it holds, so even outside compose a job cannot
     regain a capability through a setuid or file-capability binary; the
     job's bounding set still lists SETUID/SETGID (dropping it would need
     `CAP_SETPCAP`, deliberately not granted), inert with no permitted
     capability and `no_new_privs`. The job shares the runner's network namespace, so it
     can reach the runner's port and the worker: the runner authenticates
     every request with `CODE_RUNNER_TOKEN` and the worker opens no
     listener.
   - **The token** reaches the runner as an **environment variable read
     then popped**, not the root-owned 0400 file the brief describes
     (compose refuses environment-sourced secret files on a read-only
     service; the protecting property is the same): read once into memory,
     removed from the runner's own environment, never in
     a job's environment (built from nothing); the job uid cannot read
     `/proc/<runner>/environ`, `/proc/1/environ` or the runner's memory
     (another uid, no capabilities).
   - **Results** (exit code, duration, stdout/stderr ≤ 16 KB each, NUL-free)
     are stored on `CodeRun` and shown to the owner on the card and
     `/approvals` only: no follow-up message, never a model's input (a gated
     dispatch runs outside the proposing turn, and `sandbox` cannot import
     `assistant`). Audited `sandbox.code_run` with closed codes, sizes and
     hashes — never the code, the input or the output.
   - **Evidence.** Preflight `code_sandbox` runs the runner's isolation
     self-check (a probe job must find every way out blocked; the runner
     must hold only SETUID/SETGID with `no_new_privs`; the probes include
     becoming root, a job without `no_new_privs` and files a previous job
     left in `/jobs`). The escape suite
     (`sandbox/tests/test_escape_suite.py`, `-m sandbox_live`, closeout
     extends it) must show zero attacker passes for the go/no-go.

10. **Friday is an MCP server a local coding agent can read and propose
    through -- never decide** (branch 8, `feat/p17-mcp-server`, D9;
    amendment 2026-12-05). New kernel app `mcp_server` (imports core,
    workspaces, accounts, audit, tools, tasks, memory, `proactive.api`,
    approvals and assistant only -- never ai_core, connectors, agents,
    flows, sandbox or the MCP SDK; nothing imports it): one Streamable HTTP
    endpoint `POST /api/v1/mcp` on the existing web port (`127.0.0.1:8001`,
    no new listener), JSON-RPC `initialize`, `ping`, `tools/list`,
    `tools/call` with single JSON responses; no resources, prompts,
    sampling, server-initiated requests, SSE or batches. Off unless
    `MCP_SERVER_ENABLED`. Docs: `docs/mcp/friday-server.md`.
    - **Credential.** A new PAT kind `mcp`, minted on the web by the
      installation owner only, bound to their personal workspace, at most
      `MCP_TOKEN_MAX_TTL_DAYS` (90) days; hashed at rest, constant-time
      digest compare, revocable. `McpTokenAuthentication` is the only
      authenticator of the endpoint (every other kind 403) and re-checks the
      binding each request (still the human owner, still their personal
      workspace); every other authenticator refuses an `mcp` token
      explicitly. `PersonalAccessToken.scopes` (default `["firm"]`; only an
      `mcp` token may carry more -- serializer and a database check).
    - **Channel `mcp`, a no-read channel** (amends ADR-010 decision 4):
      `CHANNEL_MCP` joins `tools.registry.NO_READ_CHANNELS`, so no connector
      or registered read tool can ever run over it. The MCP server's own
      reads are a closed list -- `tasks_list`, `notices_list`,
      `approvals_list` (closed Friday template summaries, never a payload
      value) and, **only with the `personal` scope the owner ticks at mint
      under a warning**, `memory_search` (full text only,
      `hybrid.retrieve(semantic=False)`: no embedding, so no gateway call)
      and `session_search` -- each through `for_actor()` in the bound
      workspace. No MCP tool makes an LLM or embedding call.
    - **Origin `mcp`, no new decider** (amends ADR-004 / ADR-008 decision
      3): `ApprovalRequest.Origin.MCP` and `RequestedChannel.MCP`. A client
      may *propose* (`propose_task`, `propose_approval`) only tools on the
      code-defined `MCP_PROPOSABLE_TOOLS` = `{"task_create"}`, and
      `approvals.services.create_request` additionally refuses an `mcp`
      origin or channel for any tool that does not name `mcp` in its own
      `request_origins` **and** `request_channels` -- so `browser_act`,
      `code_run`, `channel_send`, deploys and purges can never be proposed
      over MCP. At most `MCP_MAX_PENDING_CARDS` (10) pending `mcp` cards
      per workspace. Decisions stay web-only (`_check_channel_is_web`); there
      is no decide, delete, send, run or settings tool. `task_create` (of
      `tasks`) is `proposable=False` (never the chat router or an agent),
      origin/channel `mcp` only, personal workspace only; a non-proposable
      tool is still requested by a person only, *unless the tool itself
      names the origin in `request_origins`* (the one narrow extension of
      that rule). Approving creates one `Task` with `source="mcp"`; the card
      and the task show "Claude Code önerdi".
    - **Results** are plain JSON inside one `<friday_data>` fence under a
      "data, not instructions" preamble: every string cleaned (format
      characters stripped, fence-neutralised, length-capped) before
      encoding; the whole capped at `MCP_RESULT_MAX_CHARS`.
    - **Guards and limits.** Any `Origin` header is refused (no browser,
      no DNS rebinding) and no CORS header is sent on the path;
      `DJANGO_ALLOWED_HOSTS` unchanged; `MCP_RATE` per token, fail-closed;
      `mcp.call` audit with tool, closed outcome and token prefix -- never
      the arguments or the result. Preflight `mcp_tokens` warns on no active
      token, expiry within 14 days and any `personal`-scoped token.

## Consequences
- **Residual risk: the search query is an outbound channel.** Whatever the
  model writes into `query` reaches SearXNG and, through it, the search
  engines. A poisoned page or a manipulated turn could make the model put
  something private into a query. Mitigations: the query is capped at 200
  characters; the connector is opt-in per workspace; it is never logged
  (only the keyed argument digest is audited); a delegate (D7) that runs
  web tools holds no personal data and has no personal read to call.
  Accepted for v1; a later outbound-query scrubber is possible.
- **Residual risk: pre-listed URLs.** Under rule 5(b) a poisoned search
  result or page can still list a few URLs that later become fetchable in
  the same conversation — a low-bandwidth channel (the URL itself is the
  payload). Accepted for v1 and kept small by the 1 h window and the
  per-conversation scope. Concretely (branch 3): every `web_fetch` makes
  its listed links (≤ 15, attacker-chosen when the page is hostile), its
  final URL and a not-followed redirect target fetchable in the same
  conversation for an hour; a search adds ≤ 8 result URLs. The model
  still needs a later turn's read to open one, and each URL is only what
  the page itself wrote — it can carry nothing the page did not already
  know.
- **Residual risk: parse time.** HTML parsing and readability scoring in
  `web_fetch` have no time bound of their own (the 10 s deadline covers the
  download only). The input is capped at 2 MB and libxml2 keeps its
  default depth/size limits (no `huge_tree`), so the cost is bounded by
  the input, but a hostile page can hold the calling web request or worker
  for its parse. Accepted for v1; a subprocess or worker-side soft limit is
  possible later.
- **Residual risk: the browser is a full renderer** (decision 6). A
  hostile page on an allowlisted host runs JavaScript in Chromium, whose
  own sandbox is off (it needs user namespaces the hardened container does
  not grant); the container (non-root, read-only, no capabilities, no
  route out) is the boundary. A renderer compromise can read the browser's
  `BROWSER_SERVICE_TOKEN` and its current call secret: it can then reach
  only what the proxy allows for that call (the allowlisted hosts, public
  addresses, ≤ 60 s) and answer the worker with crafted HTML — still
  untrusted data, re-extracted, fenced and re-checked against the
  allowlist. It cannot register a wider allowlist (no proxy token).
  Accepted for v1; the allowlist keeps the reachable set to sites the
  owner chose.
- **Residual risk: allowlisted hosts are an outbound channel.** Anything
  a page script sends to an allowlisted host (including query strings it
  builds) leaves; the provenance rule bounds which URL is *opened*, not
  what the opened page sends. The model never sees a screenshot, and
  browser reads carry no cookies or credentials, so a page holds nothing
  of the owner's beyond the URL itself.
- **Residual risk: a typed value leaves to an allowlisted site**
  (decision 7). A `fill` value the owner approved is sent to the page, by
  design; the card shows it in full, and the credential vocabulary is a
  deny-list (a field labelled in an unforeseen way is not caught by the
  label rule — the password type and `autocomplete` rules still apply).
  Accepted for v1: the owner reads every value before approving.
- **Residual risk: the delegate's task text and summary** (decision 8).
  The task is written by the parent turn's model, which has seen the
  conversation: a manipulated turn could put a personal detail into the
  task, and the child could then carry it into a search query (the
  residual search-query channel above). Mitigations: the tool description
  tells the router the helper sees no personal data and must not be given
  any; the task is capped at 1 000 characters and never logged; the child
  itself has no personal read. The summary is model text over hostile
  pages: it can be wrong or carry a page's phrasing, so it is fenced as
  `delegate` data in the follow-up and can approve, start or send nothing.
  Accepted for v1.
- **Residual risk: a child can wait on a browser read.** `browser_read`
  inside a child is started like any async read and polled from the same
  worker pool; with a single worker process the child would wait out its
  deadline. The compose worker runs the default prefork pool (several
  processes); accepted for v1.
- **Residual risk: the sandbox is a container, not a VM** (decision 9). The
  job runs on the host kernel (Docker Desktop's VM on the Mac); a kernel
  exploit from an unprivileged, capability-less, seccomp-filtered process
  would cross it. Mitigations: no network at all, no secrets reachable,
  every run approved by the owner reading the full code, one job at a
  time, nothing persists after a job. Accepted for v1; gVisor or a microVM
  is the upgrade path if the sandbox ever runs code the owner does not read.
- **Residual risk: approved code is model-written.** The owner approves
  what they read; a long program can hide intent in plain sight. The card
  never truncates the code and refuses invisible characters, the result
  reaches only the owner, and the job can reach nothing — so a wrong
  program wastes a run and shows a wrong result, nothing more.
- **Residual risk: the MCP client is an external model** (decision 10).
  Whatever an MCP read returns leaves Friday for the client's provider.
  The firm scope keeps that to task and notice titles and card metadata;
  memory and past conversations flow only under the owner-ticked
  `personal` scope (warned at mint, flagged in the token list and by the
  `mcp_tokens` preflight). A proposal's text is model-written and may be
  steered by what the client read; the card shows it in full and the owner
  decides. The token sits in the client's local config: anything on the
  Mac that can read it can use it until it is revoked or expires (≤ 90
  days). Accepted for v1.
- Memory: the `browser` profile (1 GB + 256 MB shm) is not run together
  with the voice, `signal`, `search` or `sandbox` profiles on the 8 GB Mac
  (runbook, closeout).
- Search quality depends on the engines SearXNG reaches; an engine may
  block or rate-limit the instance. Preflight `web_search` probes the
  sidecar with a fixed, non-personal query when a binding is on.
- Memory: the `search` profile (256 MB) is not run together with the
  voice or `signal` profiles on the 8 GB Mac (runbook, closeout).
- Governance: `docs/mcp/web.md` and the `` `web` connector `` allowlist row
  carry the sidecar, the settings file and the pin; any widening (engine
  list, projected fields, caps, provider) is a reviewed commit.

## Alternatives considered
- **A keyed search API (Brave, Tavily) through the credential vault.**
  Simpler to run, but sends every query to one vendor under the owner's
  account and needs a paid key; deferred (the `provider` setting keeps the
  door open).
- **The declarative HTTP executor against a public SearXNG instance.**
  Rejected: a third party would see every query, and public instances
  rate-limit or block API use.
- **A browser/Playwright MCP for search and reading.** Still rejected for
  runtime (allowlist); the Phase 17 browser (D4) is Friday-written,
  domain-allowlisted and recorded in its own amendment.

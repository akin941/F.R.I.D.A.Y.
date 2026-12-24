# Runbook — Agent tools (Phase 17, ADR-021)

Phase 17 is complete (2026-12-05). Friday can search past conversations,
search the web, read a page, read or screenshot a page in a real browser,
fill a form behind an approval card, hand a research sub-task to a bounded
helper, run a short Python program behind an approval card, and answer
Claude Code / Codex as a local MCP server. This runbook covers turning each
of these on, the memory budget on the 8 GB Mac, the preflight rows and the
live security suites.

> **Phase 19 (ADR-023):** `make preflight` / `manage.py preflight` now
> calls only local and fake provider rows; every cloud provider row prints
> `WARN  provider:<name>  owner step: cloud call skipped` (never a go/no-go
> failure). A step below that needs a cloud row's PASS runs
> `make preflight-owner` (owner only, on a terminal: `FRIDAY_OWNER_PROBE=1`
> plus a typed `yes`).

Every tool keeps Friday's rules (ADR-021):

- **Untrusted data.** Everything fetched from the internet (search hits,
  pages, rendered DOM, a delegate's summary) reaches the model only inside a
  `<connector_result>` fence. It is never an instruction and can never
  approve, start or send anything.
- **URL provenance.** `web_fetch`, `browser_read`, `browser_screenshot` and
  `browser_act` open a URL only when you wrote it in your own message, or a
  `web_search`/`web_fetch` of **this conversation** listed it within the
  last hour. Anything else gets "Bu adresi mesajında yazarsan açarım." and
  nothing is fetched.
- **Cards for changes.** `browser_act` and `code_run` run only after you
  approve their card on the web, once, never unattended. An MCP client can
  read and propose. It can never decide.
- **No private address.** Every guarded dial, and every request the
  browser makes through its egress proxy, refuses private, loopback,
  link-local, CGNAT and IPv4-mapped addresses, IP literals, userinfo and
  ports other than 80/443.
- **Web chat only.** None of these tools runs from a channel turn
  (Telegram, Discord, Slack, Signal, email): a channel asking for one gets
  a plain chat answer or "send this from the web chat" text. The `mcp`
  channel runs no connector read.
- **Every model call** goes through the gateway with a `ModelUsage` row.
  The MCP path makes no model or embedding call at all.

## Owner steps at a glance

Every sidecar is behind a compose **profile that is off by default**, and
every image is pinned by you (a digest you reviewed). Pins go in
`deploy/docker/.env`; nothing in the repository pins them for you. The
bearer tokens are written by `make secrets` (idempotent: it only adds keys
that are missing).

| Feature | Pin in `deploy/docker/.env` | Profile / service | Turn on | Details |
|---|---|---|---|---|
| Session search | none | none (Postgres index) | always on (`/chat` search box, `session_search` read) | [Session search](#session-search-d6) |
| Web search | `SEARXNG_IMAGE=repo@sha256:…` | `search` / `searxng` (256 MB) | `/connectors` → **Web** binding | [Web search and fetch](#web-search-and-web-fetch-d2-d3) |
| Web fetch | none | none (from web/worker) | the same **Web** binding | [Web search and fetch](#web-search-and-web-fetch-d2-d3) |
| Browser read / screenshot | `BROWSER_PLAYWRIGHT_IMAGE`, `EGRESS_PROXY_PYTHON_IMAGE` | `browser` / `browser` (1 GB + 256 MB shm) + `egress-proxy` (128 MB) | `/connectors` → **Tarayıcı** binding + allowlist | [Browser](#browser-d4) |
| `browser_act` | as browser | as browser | as browser; each run is a card | [browser_act](#browser_act-d5) |
| `agent_delegate` | as web (browser optional) | as web | the **Web** binding | [Delegate](#agent_delegate-d7) |
| `code_run` | `CODE_RUNNER_PYTHON_IMAGE` | `sandbox` / `code-runner` (384 MB) | `CODE_RUNNER_TOKEN` set (by `make secrets`); each run is a card | [Code sandbox](#code_run-d8) |
| MCP server | none | none (path on web `127.0.0.1:8001`) | `MCP_SERVER_ENABLED=true` + an `mcp` token | [MCP server](#friday-as-an-mcp-server-d9) |

After any change: `make preflight` and read the `agent_tools` group
([preflight rows](#preflight-rows)).

## Memory budget (8 GB Mac)

Postgres already crashes under memory pressure on this Mac, so the agent
tool profiles are **not run together with the live voice stack**
(`friday-voice` and its local speech models) **or the `signal` profile**:

| Profile | Services | Limit |
|---|---|---|
| `browser` | `browser` + `egress-proxy` | 1 GB + 256 MB shm, + 128 MB |
| `search` | `searxng` | 256 MB |
| `sandbox` | `code-runner` | 384 MB |

- Start one profile for the work at hand and stop it afterwards
  (`docker compose --profile browser stop browser egress-proxy`).
- `browser` is the large one: do not run it together with `search` and
  `sandbox` either. `search` + `sandbox` together (640 MB) is fine when
  voice and `signal` are down.
- A profile that is down is safe: its binding's reads fail with a closed
  code (`unreachable`, `proxy_unavailable`), an approved `code_run` ends
  `failed`, and preflight reports it. Nothing falls back to another path.

## Session search (D6)

Nothing to start: a GIN index over the existing message text
(`to_tsvector('simple', content)`), created by `migrate`.

- `/chat` has a search box (your own conversations only, never another
  member's, in any workspace). The `session_search` read (personal class,
  web and voice) lets the chat look up past turns; results are fenced as
  `source="sessions"`. A chat with a file you kept from the cloud is found by
  the search box and by another such chat, never by an ordinary chat or over MCP.
- Check: `make preflight` → `session_search_index` PASS. FAIL means the
  index is missing (run `make migrate`) or the planner stopped using it.

## Web search and web fetch (D2, D3)

`web_search` asks a local SearXNG sidecar (profile `search`); `web_fetch`
opens one public `http(s)` page from web/worker through the guarded dial
(DNS name only, every address public, IP-pinned, ≤ 3 same-host https
redirects, `text/html`/`text/plain`, 2 MB, 10 s) and extracts readable text.
Governance twin: `docs/mcp/web.md`.

1. **Pin the image.** In `deploy/docker/.env` set
   `SEARXNG_IMAGE=searxng/searxng@sha256:<digest you reviewed>`. Unset → the
   service has no image and the profile refuses to start.
2. **Secrets.** `make secrets` (writes `SEARXNG_SECRET`).
3. **Start it.** `docker compose -f deploy/docker/compose.yml --profile search up -d searxng`.
   Settings come read-only from `deploy/searxng/settings.yml` (JSON on,
   limiter, image proxy and result-page plugins off, a short engine list).
4. **Turn it on.** `/connectors` → **Web** → enable (personal workspace
   only). This one binding covers `web_search`, `web_fetch` and the
   delegate.
5. **Check.** `make preflight` → `web_search` PASS (SearXNG answered the
   fixed probe query).

Limits: `WEB_SEARCH_PER_HOUR` (60) and `WEB_FETCH_PER_HOUR` (60) per
workspace. The query is capped at 200 characters and never logged (its
digest is audited as `connector.read`).

## Browser (D4)

A Friday-written Playwright service (`browser`) renders pages in a fresh
Chromium per call; its **only** way out is the `egress-proxy` sidecar, which
lets a request through only for a host on your allowlist that resolves to
public addresses. `browser_read` returns the rendered text (fenced as
`source="browser"`); `browser_screenshot` stores a PNG you see beside the
reply (7 days) and the model only learns "ekran görüntüsü alındı".
Governance twin: `docs/mcp/browser.md`.

1. **Pin the base images.** In `deploy/docker/.env` set
   `BROWSER_PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright/python@sha256:<digest>`
   and `EGRESS_PROXY_PYTHON_IMAGE=python@sha256:<digest>` (digests you
   reviewed). Unset → the build fails and the profile cannot start.
2. **Secrets.** `make secrets` (writes `BROWSER_SERVICE_TOKEN` for the
   worker and the browser, `BROWSER_PROXY_TOKEN` for the worker and the
   proxy; the browser never holds the proxy's token).
3. **Start it** (stop voice, `signal`, `search` and `sandbox` first):
   `docker compose -f deploy/docker/compose.yml --profile browser up -d --build browser egress-proxy`,
   then restart the worker so it picks up the tokens.
4. **Turn it on.** `/connectors` → **Tarayıcı** → enable, then add the
   hosts it may open to the allowlist (owner only; a DNS name, optionally
   with its subdomains). Keep the list short: every allowlisted host is a
   place a page script can send data to.
5. **Check.** `make preflight` → `browser_sidecar` PASS (healthy, allowlist
   not empty) and `browser_egress` PASS (the proxy refused a private address
   and a host off the allowlist).

Limits: `BROWSER_PER_HOUR` (30) per workspace, `BROWSER_TIMEOUT_SECONDS`
(30), one call at a time. Pages from non-allowlisted subresource hosts
render incompletely (accepted). Each proxy decision is one log line:
`docker compose logs egress-proxy | grep "egress deny"` (host, port and a
closed reason; never a path, query or body).

## `browser_act` (D5)

A card holding a start URL and ≤ 10 steps (`goto`, `click`, `fill`,
`select`, `check`, `submit`, `wait_for`). The card shows every step and
every typed value in full; you approve it on the web; it runs once and
returns a closed outcome code and a screenshot of the final page (no page
text goes back to the model).

- Ask for it in the **web** chat with the URL in your message (or one a
  search of the conversation listed). The chat shows a draft; confirm it
  to create the card, then approve it on the card or `/approvals`.
- Refused before a card exists and again in the sidecar: a password field,
  `autocomplete` `cc-*`/`current-password`/`new-password`/`one-time-code`,
  a field labelled as a credential or payment field, a card number or IBAN
  value (`credential_field`), any file input (`file_input`), any host off
  the allowlist (`host_not_allowed`). Friday never types credentials or
  payment data: do those steps yourself.
- A flow may only propose it through an `approval` step.

## `agent_delegate` (D7)

A web-chat turn can hand a research task to a depth-1 helper. The helper
sees only the task text (no conversation, memory or profile), may call only
`web_search`, `web_fetch` and `browser_read`, at most 6 reads and 8 model
calls in 120 s, then writes one summary that comes back as a follow-up
fenced as `source="delegate"`.

- Needs the **Web** binding (browser reads also need the browser profile
  and allowlist). One running helper per conversation;
  `AGENT_DELEGATE_PER_DAY` (20) per workspace.
- It holds no personal data and has no personal read to call; do not put
  personal details in the task you ask for.

## `code_run` (D8)

A card holding a Python program (stdlib only, ≤ 20 000 characters) and an
optional `input_json` (≤ 64 KB). Approve on the web → the worker sends it to
the `code-runner` sidecar, which runs it as an unprivileged uid with no
network, CPU 10 s, 256 MB, 15 s wall clock, output ≤ 16 KB per stream. The
result (stdout, stderr, exit code, duration) appears **on the card only**:
no follow-up message, no model ever sees it. Governance twin:
`docs/mcp/code-sandbox.md`.

1. **Pin the base image.** `CODE_RUNNER_PYTHON_IMAGE=python@sha256:<digest>`
   in `deploy/docker/.env`. Unset → the build fails.
2. **Secrets.** `make secrets` (writes `CODE_RUNNER_TOKEN`; only the worker
   and the runner hold it; no job ever does).
3. **Start it** (not with voice, `signal` or `browser`):
   `docker compose -f deploy/docker/compose.yml --profile sandbox up -d --build code-runner`,
   restart the worker.
4. **Use it** from the web chat ("kodla hesapla …"): confirm the draft,
   read the full code on the card, approve.
5. **Check.** `make preflight` → `code_sandbox` PASS (every isolation
   probe blocked, runner root with only `CAP_SETUID`/`CAP_SETGID`).
6. **Escape suite** (go/no-go, below).

## Friday as an MCP server (D9)

`POST /api/v1/mcp` on the existing web port (`127.0.0.1:8001` only):
`tasks_list`, `notices_list`, `approvals_list`, `memory_search` and
`session_search` (the last two only for a token with the `personal`
scope), `propose_task` and `propose_approval` (closed allowlist:
`task_create` only). No decide, delete, send, run or settings tool.
Client setup in full: `docs/mcp/friday-server.md`.

1. In `deploy/docker/.env` set `MCP_SERVER_ENABLED=true` and restart `web`.
2. On the web: `/integrations` → *Yeni token* → kind *MCP istemcisi
   (Claude Code / Codex)*, your personal workspace, ≤ 90 days. Leave
   *Kişisel verilere erişim* unticked unless you need memory/session search
   (it sends memory and past conversations to the client's model provider).
3. Add it to Claude Code (the token is shown once; it goes into the
   client's own config, never into this repository or `deploy/docker/.env`):

   ```bash
   claude mcp add --transport http friday http://127.0.0.1:8001/api/v1/mcp \
     --header "Authorization: Bearer <your mcp token>"
   ```

4. In Claude Code, `/mcp` lists `friday`. A proposed task shows on
   `/approvals` as "Claude Code önerdi"; you decide it there.
5. **Check.** `make preflight` → `mcp_tokens` PASS.
6. **Stop.** Revoke the token on `/integrations`, or set
   `MCP_SERVER_ENABLED=false` (the endpoint then answers 404).

Limits: `MCP_RATE` (60/min per token), `MCP_MAX_PENDING_CARDS` (10 pending
`mcp` cards per workspace), `MCP_RESULT_MAX_CHARS` (16 000), request body
≤ 256 KB (a larger one is refused with JSON-RPC error 413 before it is
read). Every call is audited as `mcp.call` (tool, outcome, token prefix;
never argument text).

## Preflight rows

`make preflight`, group `agent_tools`. Every row is PASS "not enabled" while
its feature is off. Messages carry closed codes only, never page text, job
output or a token.

| Row | PASS | WARN | FAIL |
|---|---|---|---|
| `session_search_index` | the GIN index exists and the search plan uses it | — | index missing (`make migrate`), or present but not used by the plan |
| `web_search` | no `web` binding; or SearXNG answered the probe with ≥ 1 result | SearXNG answered with no usable result (engines unreachable or blocking) | pin mismatch; `WEB_SEARCH_URL` refused (loopback or `searxng` only); SearXNG did not answer (`unreachable`, `timeout`, …): start the `search` profile |
| `browser_sidecar` | no `browser` binding; or both pins match, `/healthz` answered with the token and the allowlist is not empty | the browser answers but the allowlist is empty (every page refused) | pin mismatch; `not_configured` (a URL refused or a token unset in the worker: `make secrets`); `unauthorized`/`unreachable`/`unhealthy`; the worker did not answer the probe |
| `browser_egress` | no `browser` binding; or the proxy refused the probe alias (`private_address`) and `example.com` (`host_not_allowed`) | — | any other answer: `status_<n>`, `refused_<reason>` (e.g. `refused_dns_failed`), `unreachable`, `proxy_unavailable` |
| `code_sandbox` | `CODE_RUNNER_TOKEN` unset; or the runner is healthy, every isolation probe `blocked`, runner root with only `CAP_SETUID`/`CAP_SETGID` and `no_new_privs` | the runner is not running (approved runs fail): start the `sandbox` profile | a probe not blocked (named); `/jobs` not clean (restart the runner); the runner's privileges wrong; any other health code; the worker did not answer |
| `mcp_tokens` | `MCP_SERVER_ENABLED=false`; or active `mcp` tokens, firm scope only | enabled with no active token; a token expiring within 14 days; any token with the `personal` scope | — |

## Live security suites (owner, profile up)

Both suites run only against the real sidecars, from the worker (the only
service on their internal networks). Without their variables every test is
skipped; they never run in the default CI path.

**Sandbox escape suite** (`backend/sandbox/tests/test_escape_suite.py`,
marker `sandbox_live`): DNS/TCP/UDP/IPv6 out, raw and packet sockets, every
Friday service name, the runner's memory/environment/`/proc`, signalling or
tracing the runner, namespace/mount/chroot syscalls, the container runtime
socket, writes outside the job dir, capabilities and root, fork bombs,
memory hogs, CPU and wall-clock limits, both output caps, file-size limit,
oversized or malformed requests, and nothing surviving into the next job.

```bash
docker compose -f deploy/docker/compose.yml --profile sandbox up -d code-runner
docker compose -f deploy/docker/compose.yml exec \
  -e CODE_RUNNER_LIVE_URL=http://code-runner:8080 \
  -e CODE_RUNNER_LIVE_TOKEN="$CODE_RUNNER_TOKEN" \
  worker uv run pytest -m sandbox_live sandbox/tests/test_escape_suite.py
```

**Browser egress suite** (`backend/connectors/tests/test_browser_egress_live.py`,
marker `browser_live`): the proxy's control API needs its token; unknown,
wrong-secret, withdrawn and expired calls are challenged (407); for a live
call only an allowlisted public DNS name on 80/443 is tunnelled, and IP
literals, userinfo, other ports, single-label/internal names, the private
probe alias and hosts off the list are refused with their closed code; the
browser needs its token, renders an allowlisted page only through the proxy
(with no registration, or an empty one, the same page fails) and refuses a
start URL off the call. Two cases need the sidecar's real DNS and egress
(`example.com`); nothing sends owner data.

```bash
docker compose -f deploy/docker/compose.yml --profile browser up -d browser egress-proxy
docker compose -f deploy/docker/compose.yml exec \
  -e BROWSER_LIVE_URL=http://browser:8080 \
  -e BROWSER_LIVE_TOKEN="$BROWSER_SERVICE_TOKEN" \
  -e EGRESS_PROXY_LIVE_URL=http://egress-proxy:3128 \
  -e EGRESS_PROXY_LIVE_TOKEN="$BROWSER_PROXY_TOKEN" \
  worker uv run pytest -m browser_live connectors/tests/test_browser_egress_live.py
```

(`$CODE_RUNNER_TOKEN` etc. are the values `make secrets` wrote to
`deploy/docker/.env`; export them in your shell for the command, never
paste them into a file in the repository.)

## Go / no-go (owner)

- Browser and web tools used in at least two real flows or chats over two
  weeks, with no unexpected egress in the proxy log
  (`docker compose logs egress-proxy`: every `allow` is a host you
  allowlisted).
- The sandbox escape suite passes with **zero** escapes, and the browser
  egress suite passes.
- Claude Code reads Friday's tasks through the MCP endpoint, and a card it
  proposed is decided on the web.

The closeout e2e (`backend/ops/tests/test_agent_tools_e2e.py`, fakes only)
covers the same journey in CI: search → fetch with provenance, browser read,
`browser_act` card → approve → run, a delegate child, `code_run` card →
approve → result on the card, MCP propose → web approve → task, and the
negatives (an unseen URL refused, MCP cannot decide, a channel turn reaches
none of these tools).

## Residual risks (summary; full text in ADR-021 Consequences)

- **The search query is an outbound channel**: capped at 200 characters,
  never logged, opt-in; a delegate holds no personal data.
- **Pre-listed URLs**: a hostile page or search hit can make a few URLs
  fetchable in the same conversation for an hour (low bandwidth).
- **Parse time**: HTML parsing has no time bound of its own (input capped
  at 2 MB).
- **The browser is a full renderer** with Chromium's own sandbox off; the
  hardened container and the per-call proxy allowlist are the boundary.
- **Allowlisted hosts are an outbound channel** for page scripts; keep the
  allowlist short.
- **A typed `browser_act` value leaves to the site** by design; the card
  shows it in full and the credential vocabulary is a deny-list.
- **The delegate's task and summary** are model text: the task may carry
  what the parent turn saw; the summary is fenced data.
- **A child can wait on a browser read** with a single worker process.
- **The sandbox is a container, not a VM**: a kernel exploit would cross
  it; no network, no secrets, owner-read code, one job at a time.
- **Approved code is model-written**: the owner approves what they read.
- **The MCP client is an external model**: what it reads leaves for its
  provider; the `personal` scope is an explicit, warned opt-in; the token in
  the client's config is usable until revoked or expired (≤ 90 days).

## Deferred (brief)

Keyed search APIs; vision on screenshots; persistent or logged-in browser
profiles; `browser_act` from a flow without a card; packages, files or
other languages in the sandbox; unattended `code_run`; MCP over stdio, SSE
streaming, resources/prompts; MCP in company workspaces; delegates from
channels/voice and depth > 1; semantic session search; company-workspace
`web`/`browser` bindings.

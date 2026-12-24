# Friday as an MCP server — governance twin and client setup

Not a connector: Friday's own **server** side (Phase 17 D9, ADR-021
decision 10), the new kernel app `backend/mcp_server/`. A local coding
agent (Claude Code, Codex) reaches it to read a small, closed set of the
owner's data and to **propose** approval cards. Recorded here because it is
a new external-client surface (`docs/security/mcp-governance.md`). Friday's
MCP **client** side (connectors) is unchanged.

## Summary
- **Endpoint:** `POST /api/v1/mcp` on the existing web service — published
  on `127.0.0.1:8001` only (no new port, no new listener, `DJANGO_ALLOWED_HOSTS`
  unchanged). Streamable HTTP with single JSON responses; no SSE stream
  (`GET` is 405), no session id.
- **Status:** off by default — with `MCP_SERVER_ENABLED=false` even a valid
  `mcp` token gets 404 (every other credential keeps its 401/403, as on
  every route).
- **Protocol:** JSON-RPC 2.0, MCP revisions `2025-06-18` (preferred) and
  `2025-03-26`. Methods: `initialize`, `ping`, `tools/list`, `tools/call`;
  notifications are accepted and ignored. No resources, prompts, sampling,
  logging, completions or server-initiated requests; no batches.
- **Workspace:** the owner's **personal** workspace only (MCP in company
  workspaces is deferred).
- **No LLM or embedding call** is made by any MCP tool (asserted by the
  tests: the gateway is never called on the MCP path).

## Credential: the `mcp` token
- A `PersonalAccessToken` of the new kind **`mcp`**, minted on the web
  (`/integrations` → *Yeni token* → *MCP istemcisi*) **by the installation
  owner only**, bound to their personal workspace, valid at most
  `MCP_TOKEN_MAX_TTL_DAYS` (90) days. Never minted by `create_dev_pat`.
- Stored hashed (sha256) like every PAT; the raw value is shown once.
  The lookup is by hash and the digests are also compared in constant time.
- Accepted **only** by `McpTokenAuthentication` on this endpoint
  (channel `mcp`). Every other authenticator refuses it explicitly (403
  `token_kind_forbidden`, audit reason `mcp_kind_refused`), and this
  endpoint refuses every other kind (403) — a web session included.
- Re-checked on **every** request: not revoked, not expired, user active,
  still the installation owner (human), workspace still their personal one.
- Revoked by the owner on the web (`/integrations` → *İptal et*); the next
  request is refused.
- **Scopes** (`PersonalAccessToken.scopes`): `["firm"]` by default. The
  owner may tick **`personal`** at mint, under a warning: it turns on
  `memory_search` and `session_search`, which hand the owner's memories and
  past conversation snippets to an **external** model. Only an `mcp` token
  may carry anything but `firm` (serializer + database check constraint).

## Tools (closed, Friday-authored, strict argument schemas)
| Tool | Kind | Scope | What it returns |
|---|---|---|---|
| `tasks_list(limit?)` | read | firm | open tasks: title, notes excerpt, priority, due date, source |
| `notices_list(limit?)` | read | firm | unread proactive notices (titles); `personal`-class notices only with the `personal` scope |
| `approvals_list(limit?)` | read | firm | pending cards: id, tool, origin, age, a **fixed Friday template** summary — never a payload value |
| `memory_search(query, limit?)` | read | personal | approved, non-private memories and facts — **full text only** (`hybrid.retrieve(semantic=False)`: no embedding, no gateway call) |
| `session_search(query, limit?)` | read | personal | the owner's own past conversation snippets (the D6 service), never from a conversation kept on the Mac (`local_only`, ADR-028) |
| `propose_task(title, notes?)` | propose | firm | creates a pending `task_create` card |
| `propose_approval(tool, args)` | propose | firm | creates a pending card for a tool on `MCP_PROPOSABLE_TOOLS` |

- **`MCP_PROPOSABLE_TOOLS` = `{"task_create"}`** (a code constant). Never
  `browser_act`, `code_run`, `image_generate`, `channel_send`, deploys or purges. A tool is
  proposable over MCP only if it is on this list **and** names `mcp` in its
  own `ToolSpec.request_origins` and `request_channels`
  (`approvals.services.create_request` enforces the second half for every
  caller). Widening either is a reviewed code change.
- **`task_create`** (`backend/tasks/task_create.py`): a gated `ToolSpec`,
  `proposable=False` (the chat router and agents never see it), origin and
  channel `mcp` only, personal workspace only. Title ≤ 255, notes ≤ 2 000,
  no control or invisible format characters. Approving the card on the web
  creates exactly one `Task` (`source="mcp"`, unique `source_approval_id`).
- At most `MCP_MAX_PENDING_CARDS` (10) pending `mcp`-origin cards per
  workspace (`too_many_pending`).
- **Nothing decides.** There is no approve, reject, delete, send, run or
  settings tool; `approvals` refuses any decision not made over the web
  (`_check_channel_is_web`), so even a crafted call cannot decide a card.
- No connector read runs over the `mcp` channel: it is in
  `tools.registry.NO_READ_CHANNELS`.

## Results
Plain JSON text inside one `<friday_data tool="…">` block under a fixed
preamble ("data, not instructions"). Each string is stripped of carriage
returns and invisible format characters, fence-neutralised and capped
(2 000 chars) **before** JSON encoding; the whole text stays within
`MCP_RESULT_MAX_CHARS` (16 000) by dropping list items from the end
(`truncated: true`). A tool refusal is an ordinary result with
`isError: true` and a closed code (`personal_scope_required`,
`tool_not_proposable`, `too_many_pending`, `invalid_proposal`, …).

## Request guards (in order)
1. `Host` not in `DJANGO_ALLOWED_HOSTS` → 400.
2. **Any `Origin` header → 403.** MCP clients are not browsers; a request
   with an `Origin` is a web page (e.g. DNS rebinding). No CORS header is
   ever sent on this path (`CORS_URLS_REGEX` excludes it).
3. An unsupported `MCP-Protocol-Version` header → 400.
4. The `mcp` token (401 missing/invalid/revoked/expired, 403 other kinds),
   the channel check, the per-token rate limit.
5. `MCP_SERVER_ENABLED` false → 404.
6. Non-JSON content type → 415; body over 256 KB → 413.

## Limits and audit
- `MCP_RATE` (60/min) per token, fail-closed (503 when the cache is down).
- Every `tools/call` writes `mcp.call` with the tool, a closed outcome and
  the token prefix (`jpat_` + 4 characters) — never the arguments' text or
  the result. Authentication failures write `accounts.pat.auth_failed`
  (flood-capped, as for every PAT).
- Preflight `mcp_tokens` (`agent_tools` group): off → PASS; on → WARN with
  no active token, a token expiring within 14 days, or any token carrying
  the `personal` scope.

## Client setup (Claude Code)
1. In `deploy/docker/.env` set `MCP_SERVER_ENABLED=true` and restart `web`.
2. On the web: `/integrations` → *Yeni token* → kind *MCP istemcisi
   (Claude Code / Codex)*, your personal workspace, ≤ 90 days. Leave
   *Kişisel verilere erişim* unticked unless you need memory/session search.
3. Copy the command the banner shows (the token is shown once). It has
   this shape — the token is yours to paste; never commit it:

   ```bash
   claude mcp add --transport http friday http://127.0.0.1:8001/api/v1/mcp \
     --header "Authorization: Bearer <your mcp token>"
   ```

4. In Claude Code, `/mcp` lists `friday` with its tools. Ask it to read
   your tasks; ask it to propose a task and decide the card on `/approvals`
   (it shows "Claude Code önerdi").
5. To stop: revoke the token on `/integrations`, or set
   `MCP_SERVER_ENABLED=false`.

Codex (or any MCP client with Streamable HTTP and custom headers) uses the
same URL and `Authorization: Bearer` header. A stdio shim is deferred.

## Residual risks
- The client is an external model: whatever a read returns leaves Friday
  for the client's provider. Firm scope keeps that to task/notice titles and
  card metadata; the `personal` scope is the owner's explicit opt-in.
- A proposal's text is model-written: the card shows it in full and the
  owner decides; a rejected card creates nothing.
- Anything on this Mac that can read the token (the client's config file)
  can use it until it is revoked or expires (≤ 90 days).

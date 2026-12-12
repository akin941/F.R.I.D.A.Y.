# `channel_slack` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/channel_slack.py`, version `1`
- **Kind:** `native` — **vault-only stub** (status `stub`, Phase 16 D1 / N2)
- **Status:** stub — no tools, no binding, no row on `/connectors`
- **Data class:** `personal`
- **Workspace types:** personal
- **Read channels:** none (channel kinds never read a connector, ADR-020)

## Purpose
Not a connector. The Slack channel of the `channels` app (Phase 16,
`docs/prompts/phase-16-channels/brief.md`) keeps its secrets in the
credential vault, which only accepts manifest names; this stub is that name.
Nothing is registered in `tools.registry` for it.

## Tools
None.

## Credentials
- `app_token`, `bot_token` — the Socket Mode app-level token (`xapp-...`) and the bot token (`xoxb-...`).
- Stored and rotated only by the owner over the web, personal workspace
  only (Phase 15 D2); decrypted only inside the channel adapter's own call.

## Sandbox and network
- The adapter (`backend/channels/adapters/slack.py`, Phase 16 branch 3,
  D4) uses **Socket Mode**: it dials out only (ADR-020), needs no public
  request URL, and nothing listens beyond 127.0.0.1. It runs inside the
  `channels` compose service (no port, 256 MB).
- Hosts (fixed names, TLS with the system trust store and hostname check):
  - `slack.com` — Web API, three methods only: `apps.connections.open`
    (app token), `conversations.open` and `chat.postMessage` (bot token;
    ≤ 3500 characters per message).
  - `wss-primary.slack.com` (any `wss://` host under `.slack.com` that
    `apps.connections.open` returns; anything else is refused as
    `bad_response`) — the Socket Mode websocket. Its URL carries a one-time
    ticket and is never logged.
- Every envelope is acked by `envelope_id` only after the message is stored;
  only `message` events with `channel_type` `im`, no `subtype` and no
  `bot_id` become turns.
- App scopes the owner grants: `connections:write` (app token);
  `im:history`, `im:read`, `im:write`, `chat:write` (bot token); event
  subscription `message.im`.
- WebSocket library: `wsproto` (already pinned,
  `docs/mcp/dependencies/node-gateway.md`) through
  `channels.adapters.wsclient`; no Slack SDK, no `websockets`.
- Errors are closed codes; Slack's own `error` strings are mapped, never
  stored or logged.

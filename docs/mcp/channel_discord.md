# `channel_discord` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/channel_discord.py`, version `1`
- **Kind:** `native` — **vault-only stub** (status `stub`, Phase 16 D1 / N2)
- **Status:** stub — no tools, no binding, no row on `/connectors`
- **Data class:** `personal`
- **Workspace types:** personal
- **Read channels:** none (channel kinds never read a connector, ADR-020)

## Purpose
Not a connector. The Discord channel of the `channels` app (Phase 16,
`docs/prompts/phase-16-channels/brief.md`) keeps its secrets in the
credential vault, which only accepts manifest names; this stub is that name.
Nothing is registered in `tools.registry` for it.

## Tools
None.

## Credentials
- `bot_token` — the bot token of the owner's Discord application (gateway intents `DIRECT_MESSAGES`, `MESSAGE_CONTENT`).
- Stored and rotated only by the owner over the web, personal workspace
  only (Phase 15 D2); decrypted only inside the channel adapter's own call.

## Sandbox and network
- The adapter (`backend/channels/adapters/discord.py`, Phase 16 branch 3,
  D4) dials out only (ADR-020); nothing listens beyond 127.0.0.1. It runs
  inside the `channels` compose service (no port, 256 MB).
- Hosts (fixed names, TLS with the system trust store and hostname check):
  - `gateway.discord.gg` — the gateway websocket
    (`wss://gateway.discord.gg/?v=10&encoding=json`); a READY
    `resume_gateway_url` is followed only when its host is under
    `.discord.gg` and its scheme is `wss` (else the fixed host is used).
  - `discord.com` — REST API v10, two calls only: `POST
    /users/@me/channels` (the peer's DM channel from its user id) and `POST
    /channels/{dm_id}/messages` (a reply, ≤ 2000 characters per message,
    `allowed_mentions.parse = []`).
- Gateway intents: `DIRECT_MESSAGES` and `MESSAGE_CONTENT` only (no guild
  intents). Guild, bot, webhook, system and self messages are dropped before
  anything is stored.
- WebSocket library: `wsproto` (already pinned,
  `docs/mcp/dependencies/node-gateway.md`) through
  `channels.adapters.wsclient`; no `discord.py`, no `websockets`. Messages
  over 1 MiB close the connection.
- Errors are closed codes (`auth_failed`, `intents_disallowed`,
  `heartbeat_timeout`, ...); the token is sent only in the identify/resume
  frame and the `Authorization: Bot` header, never logged.

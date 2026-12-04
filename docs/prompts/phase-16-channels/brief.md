# Phase 16 — Channels (brief)

Status: written 2026-12-04 after Phase 15 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 16, owner decision
v2-d3: outbound-only channels while Friday is local; v2-d4: no WhatsApp).
Integration branch: `integ/phase-13`. Everything stays on this Mac:
every adapter **dials out** (long polling, a websocket gateway, Socket
Mode, a local daemon, IMAP); nothing new listens anywhere, and no port is
opened beyond 127.0.0.1.

## Goal
Reach Friday from the chat apps the owner already uses, the way
OpenClaw and Hermes do, without widening Friday's rules. A channel turn
is **low trust**: it may read and propose, never approve (ADR-004,
ADR-015 style); a sender nobody paired is never answered; untrusted
inbound text is fenced as data; every turn and every send is audited
with the text scrubbed; outbound messages Friday starts on its own are
gated cards.

## Baseline (what exists)
- `integrations` (MVP 9): Telegram over a **public webhook**
  (`TelegramWebhookView`, secret header), a web-minted `/link <code>`
  (`TelegramLinkCode` → `LinkedTelegramChat`, one Conversation per link),
  per-message revalidation of the user and membership, a relay rate limit
  mirroring the `chat` throttle, private chats only, replies chunked at
  4096. `CHANNEL_TELEGRAM` is low trust; no connector read is allowed on
  it (ADR-010 decision 4).
- `connectors.manifests.ntfy`: a gated `ntfy_publish` write (topic is a
  card argument). Phase 16 does **not** add a second ntfy path; "ntfy
  notices" means flows and Friday propose `ntfy_publish` cards, already
  possible.
- Import-linter: `integrations` may import `assistant`; `assistant`,
  `approvals` and `agents` may not import `integrations`.

## Decisions

### D1 A `channels` kernel app — branch 1
- New kernel app `channels` (generalises the Telegram relay; Telegram's
  own models stay in `integrations` until branch 2 moves it). Same
  import position as `integrations`: may import `core`, `workspaces`,
  `accounts`, `audit`, `assistant`, `approvals.services` (only to
  *create* cards, never to decide them); nothing but `ops` (tests,
  preflight) and `hud` may import `channels`. New import-linter
  contracts pin both directions.
- Models (all `WorkspaceScopedModel`, personal workspaces only):
  - `ChannelAccount` — one configured adapter instance: `kind`
    (`telegram`, `discord`, `slack`, `signal`, `email`), `enabled`,
    `personal` (owner flag, default **False**), `state` (poll cursor /
    IMAP UID, JSON, never a secret), `last_ok_at`, `last_error`
    (a code, never provider text). Secrets live in the Phase 15 vault
    under `channel_<kind>/<name>` or env, never on the row.
  - `ChannelPeer` — one paired sender on one account: `external_id`
    (chat/user/address, unique per account), `display` (truncated,
    scrubbed), `user` (the owner), `conversation`, `paired_at`,
    `revoked_at`.
  - `PairingRequest` — `account`, `external_id`, `code` (8 chars from an
    unambiguous alphabet, hashed at rest, sha256), `expires_at` (+1 h),
    `attempts`, `status` (`pending`/`approved`/`denied`/`expired`).
- **One inbound pipeline** `channels.inbound.handle(account, envelope)`;
  every adapter only normalises to an `Envelope(external_id, text,
  message_id, is_direct)` and calls it. In order: drop non-direct
  messages (groups/channels are never relayed); dedupe on
  `(account, message_id)` (cache, 24 h); unknown sender → pairing
  (D2); revoked peer → silence; revalidate user active + member;
  per-peer **and** per-account rate limits (the `chat` throttle and
  `CHANNEL_INBOUND_PER_HOUR`); then the same
  `classify_intent → build_gateway_stream → persist` path the Telegram
  relay runs, with `channel = account.kind` (each a new low-trust
  constant in `core.channels` and `Message.Channel`/`ApprovalRequest`
  choices, migration included). Replies go back through the adapter's
  `send(peer, text)` with its own chunking.
- **Personal data.** A turn on an account with `personal=False` runs
  with the conversation's `personal_data` forced off **and** no
  personal-class context: `build_context` gets a `personal_context=False`
  switch that skips personal memory overlay and personal connector
  follow-ups. A `personal=True` account behaves like today's Telegram.
  Flipping the flag is a web-only owner action, audited.
- **Never approve.** Channel turns create cards (tool requests, task
  drafts) exactly like Telegram today; every approve/reject endpoint
  already refuses non-web channels — tests assert it for each new
  constant. No in-channel "yes" ever decides a card.
- **Untrusted text.** Inbound text enters the prompt only as the user
  turn (as today); email bodies (D6) are fenced as untrusted content and
  never the user turn.
- **Audit.** `channel.turn` (account kind, peer id hash, lengths,
  outcome), `channel.pairing.*`, `channel.account.*`. No message text,
  no secrets, no raw external ids (sha256 prefix only).

### D2 Pairing — branch 1
- An unknown direct sender gets one reply: "Friday: pairing code
  ABCD-EFGH, ask the owner to approve it" and a `PairingRequest`; at
  most one pending request per `(account, external_id)`, at most 10
  pending per account, re-sends within the hour repeat nothing.
- The owner approves or denies on `/integrations` (web only, JWT); the
  approver types the code, and the request must match it (constant-time
  compare against the hash). 5 wrong codes on an account lock pairing
  on that account for an hour (audited, preflight WARN).
- Approval creates the `ChannelPeer` and its Conversation
  (`create_conversation`). Revoking a peer is a web action; it keeps the
  Conversation (owner deletes stay trash moves, ADR-009).
- Telegram's existing web-minted `/link <code>` stays as a second path
  for Telegram only.

### D3 Telegram on long polling — branch 2
- `integrations` Telegram moves onto `channels`: an adapter that polls
  `getUpdates` (timeout 25 s, `offset` from `ChannelAccount.state`) from
  a dedicated worker process `manage.py run_channels` (one compose
  service `channels`, no published port). The webhook view stays but is
  off by default (`TELEGRAM_MODE=poll|webhook`, default `poll`); in poll
  mode the adapter calls `deleteWebhook` once at start.
- Data migration: each `LinkedTelegramChat` becomes a `ChannelPeer` on a
  `ChannelAccount(kind=telegram, personal=True)` (today's behaviour is
  personal); `TelegramLinkCode` keeps working and now creates peers.
- Existing Telegram tests keep passing or are rewritten onto the new
  pipeline with the same assertions (private only, revalidation, rate
  limit, chunking, no connector reads).

### D4 Discord and Slack — branch 3
- **Discord**: a bot over the gateway websocket (`discord.py` is not
  added; a small client on `websockets` + `httpx`, intents
  `DIRECT_MESSAGES` + `MESSAGE_CONTENT` for DMs only). Token in the
  vault (`channel_discord/bot_token`). Guild messages are dropped.
- **Slack**: Socket Mode (`apps.connections.open` with an app-level
  token, then the websocket; ack every envelope). Only `message.im`
  events. Tokens `channel_slack/app_token` and `bot_token`.
- Both: reconnect with capped backoff, heartbeat, fake servers in tests;
  hosts added to the governance twins (`docs/mcp/` style docs under
  `docs/channels/`).

### D5 Signal — branch 4
- Through a local `signal-cli` daemon in JSON-RPC mode over a Unix
  socket or 127.0.0.1 (compose sidecar, no published port; registration
  and linking are owner steps documented in the runbook). Friday never
  stores the Signal account key; the daemon's data volume is the owner's.
- If the sidecar image cannot be pinned to a reviewed digest, the branch
  ships the adapter + fake-daemon tests and the runbook only, with the
  sidecar off.

### D6 Email — branch 5
- Inbound: IMAP over TLS (IDLE when offered, else poll every 2 min) on
  one owner-chosen folder; credentials in the vault. A message from a
  paired address (pairing by reply code, D2) becomes a turn whose user
  text is the **subject + first 2 000 characters of the plain-text part**,
  fenced; HTML is stripped, attachments ignored, `Auto-Submitted`/
  bulk/list mail dropped (loop guard).
- Outbound: replies to a paired peer's own turn are sent over SMTP
  directly (they answer a message the owner's peer just sent, the same
  as every other channel's reply); **anything Friday starts itself** —
  a flow or a tool proposing an email — goes through a gated
  `channel_send` card (D7).
- SPF/DKIM are not checked by Friday; the runbook says pairing an email
  address trusts whoever controls that mailbox, so the owner pairs only
  their own addresses.

### D7 `channel_send` — the outbound gated tool — branch 6
- A write tool `channel_send(peer, text)` registered in `tools` (gate
  `channel_send`, `draft_arguments=True`), executed only after web
  approval; the peer must be paired, unrevoked and on an enabled
  account; text ≤ 4 000 characters. Flows may propose it (ADR-019:
  writes are cards). Audited like every connector write.

### D8 Preflight and UI — each branch adds its rows
- Preflight: `channels_accounts` (each enabled account has its secrets;
  WARN otherwise), `channels_poll` (last_ok_at within 10 min for each
  enabled account; WARN), `channels_pairing` (locked accounts, pending
  requests; WARN), `channels_listen` (FAIL if any channels compose
  service publishes a port).
- `/integrations`: accounts (enable, personal flag), peers (revoke),
  pending pairing requests (approve with code / deny). Owner-only, web
  only, permission tests role × endpoint.

## Branches
1. `feat/p16-channels-core` — D1, D2, preflight rows, UI, ADR-020 draft.
2. `feat/p16-telegram-poll` — D3.
3. `feat/p16-discord-slack` — D4.
4. `feat/p16-signal` — D5.
5. `feat/p16-email` — D6.
6. `feat/p16-channel-send` — D7.
7. `chore/p16-closeout` — e2e (unknown sender → pairing → approved →
   turn → card created but not decidable in-channel), runbook
   `docs/runbooks/channels.md`, status.

Each branch: ruff + format + `lint-imports` + full pytest green (known
env-only failures listed in the Mac handoff), an independent Sonnet
review to APPROVE, then merge into `integ/phase-13` and push.

## ADR
ADR-020 "Outbound-only channels and sender pairing" (Proposed): channel
kinds are low trust; pairing by owner-approved code; non-personal
accounts carry no personal context; no inbound listener while Friday is
local; WhatsApp out of scope (v2-d4).

## Go / no-go
Two weeks of daily use on two channels with zero answered turns from an
unpaired sender, zero cards decided from a channel, and no listener
beyond 127.0.0.1 (preflight `channels_listen`).

## Out of scope
WhatsApp; group chats; voice notes and attachments; read receipts and
typing indicators; multi-user peers; Matrix/IRC (later wave).

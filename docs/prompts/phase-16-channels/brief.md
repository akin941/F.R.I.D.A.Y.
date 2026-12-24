# Phase 16 — Channels (brief)

Status: written 2026-12-04 after Phase 15 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 16, owner decision
v2-d3: outbound-only channels while Friday is local; v2-d4: no WhatsApp);
revised the same day after an independent review (REVISE: 7 major,
6 minor). Integration branch: `integ/phase-13`. Everything stays on this
Mac: every adapter **dials out** (long polling, a websocket gateway,
Socket Mode, a local daemon, IMAP); nothing new listens anywhere, and no
port is opened beyond 127.0.0.1.

Status (2026-12-05): **Complete.** All seven branches are merged on
`integ/phase-13` after independent review: 1 `feat/p16-channels-core`
(the `channels` kernel app, one inbound pipeline, pairing, empty-context
non-personal turns, `/integrations` UI, preflight rows), 2
`feat/p16-telegram-poll` (long polling from `run_channels`, `/link` pairs
a peer, MVP 9 links migrated), 3 `feat/p16-discord-slack` (gateway and
Socket Mode sessions over `wsproto`, one thread per account under the
advisory lock), 4 `feat/p16-signal` (a `signal-cli` linked-device sidecar,
profile `signal`, no image pinned by the repo), 5 `feat/p16-email` (IMAP
polled every 2 min, SMTP replies over TLS, owner-initiated pairing by
mailed code, `channels_email_auth`), 6 `feat/p16-channel-send` (the gated
`channel_send` with per-peer daily cap; email refused as
`unsupported_kind`) and 7 `chore/p16-closeout` (the channels e2e in
`ops/tests/test_channels_e2e.py`, whole-word longest-match contact check,
SMTP host-guard codes, runbook `docs/runbooks/channels.md` with the owner
steps and preflight rows). Deferred: WhatsApp (v2-d4), group chats,
attachments and voice notes, Matrix/IRC, channel connector reads, IMAP
IDLE, `channel_send` over email, and live checks against real Discord,
Slack, Signal and mail servers (every adapter is tested against fakes
only). The go/no-go (two weeks on two channels) is the owner's.

## Goal
Reach Friday from the chat apps the owner already uses, the way
OpenClaw and Hermes do, without widening Friday's rules. A channel turn
is **low trust**: it may chat and propose **as text**, never create or
decide a card (ADR-004, ADR-015 style); a sender nobody paired is never
answered beyond a pairing notice; untrusted inbound text is fenced;
every turn and every send is audited without message text or raw ids;
outbound messages Friday starts on its own are gated cards.

## Baseline (verified against the code)
- `integrations` (MVP 9): Telegram over a **public webhook**
  (`TelegramWebhookView`, secret header), a web-minted `/link <code>`
  (`TelegramLinkCode` → `LinkedTelegramChat`, one Conversation per link),
  per-message revalidation of the user and membership, a relay rate limit
  mirroring the `chat` throttle, private chats only, replies chunked at
  4096 and sent **directly** (`telegram_client.send_message`) — a reply
  to the owner's own turn is not a gated send today.
- Telegram turns create **no** `ApprovalRequest`: tool-request drafting
  is limited to `web` and `node_voice` (`assistant/services.py`
  ~506-509); the relay appends "send this from the web chat…" text
  (`integrations/tasks.py` `_draft_description`). Approve/reject refuse
  any non-web channel at the service layer
  (`approvals/services.py` `_check_channel_is_web`).
- `CHANNEL_TELEGRAM` is low trust; no connector read is allowed on it
  (ADR-010 decision 4, `tools/registry.py` ~248-254).
- `Conversation.personal_data` is one-way (only
  `mark_conversation_personal_data` sets it; True = local providers
  only). The personal overlay already runs only on `CHANNEL_WEB`
  (`assistant/context.py` ~405), but the workspace's own memories and
  knowledge chunks reach every channel's prompt.
- The credential vault accepts only `connector` names in
  `known_connectors()` (`connectors/credentials.py`), i.e. manifests.
- `connectors.manifests.ntfy` already offers a gated `ntfy_publish`.

## Decisions

### D1 A `channels` kernel app — branch 1
- New kernel app `channels`. It may import `core`, `workspaces`,
  `accounts`, `audit`, `assistant`, `tools` (to register D7) and
  `connectors.credentials` (vault reads); it does **not** import
  `approvals` (it creates no cards). Only `ops` and `hud` may import
  `channels`. Branch 1 adds contracts: `assistant`, `approvals`,
  `agents`, `tools`, `connectors`, `flows` must not import `channels`;
  `channels` must not import `approvals`, `agents`, `flows`; and adds
  `channels` to the existing `core`-independence and `config`-import
  lists (`pyproject.toml` ~148, ~153).
- Models (all `WorkspaceScopedModel`, personal workspaces only):
  - `ChannelAccount` — `kind` (`telegram`, `discord`, `slack`,
    `signal`, `email`), `enabled`, `personal` (owner flag, default
    **False**), `pairing_mode` (`reply` | `silent`, default `silent` for
    every kind except Telegram), `state` (poll cursor / IMAP UID, JSON,
    never a secret), `last_ok_at`, `last_error` (a code, never provider
    text), `pairing_locked_until`.
  - `ChannelPeer` — `account`, `external_id` (an **immutable** id:
    Telegram chat id, Discord user id, Slack `team:user`, Signal UUID,
    lowercased email address; unique per account), `display`
    (truncated, scrubbed), `user` (the owner), `conversation`,
    `paired_at`, `revoked_at`.
  - `PairingRequest` — `account`, `external_id`, `code_hash` (sha256 of
    an 8-character code from an unambiguous alphabet — hygiene only; the
    code is not a secret against the database), `expires_at` (+1 h),
    `status` (`pending`/`approved`/`denied`/`expired`).
  - `InboundMessage` — `(account, message_id)` **DB-unique** dedupe row
    with `received_at` and `outcome`; swept after 7 days.
- **Secrets.** Each kind has a manifest stub in `connectors/manifests`
  (`channel_telegram`, `channel_discord`, `channel_slack`,
  `channel_signal`, `channel_email`; status `active`, **no tools**,
  personal workspaces) only so the vault accepts its credentials:
  Telegram `bot_token`; Discord `bot_token`; Slack `app_token`,
  `bot_token`; Email `imap_password`, `smtp_password` (host/user/port
  are non-secret account `state`). Signal needs none (D5). Telegram
  reads the vault first and falls back to `TELEGRAM_BOT_TOKEN` env.
  Governance twins under `docs/mcp/` as usual.
- **One inbound pipeline.** Adapters only normalise to an
  `Envelope(external_id, text, message_id, is_direct, subject=None)`,
  insert the `InboundMessage` row (a duplicate is dropped), and
  **enqueue** the Celery task `channels.tasks.process_inbound` — they
  never run the LLM inline. A poll cursor advances only after the
  enqueue's transaction commits. The task: drop non-direct messages;
  unknown sender → D2; revoked peer → silence; revalidate the user is
  active and a member; per-peer (the `chat` throttle) and per-account
  (`CHANNEL_INBOUND_PER_HOUR`, default 60) rate limits; then the same
  `classify_intent → build_gateway_stream → persist` path the Telegram
  relay runs, with `channel = account.kind`. Each kind is a new
  low-trust constant in `core.channels`, `Message.Channel` and
  `ApprovalRequest.RequestedChannel` (migrations), and in the set the
  tool registry refuses reads on.
- **Reads.** New kinds get **no** connector reads (like Telegram;
  ADR-010 decision 4 extended). This narrows the plan's "may read" to
  "may chat"; recorded in ADR-020 as a deliberate change.
- **Cards.** Channel turns never create an `ApprovalRequest`: drafting
  stays limited to `web`/`node_voice`; channels get the same
  "do it from the web" text as Telegram today. Tests call
  `approve_request`/`reject_request` with every new constant and assert
  refusal, and assert no `ApprovalRequest` row after a tool-shaped turn.
- **Personal data.** A turn on an account with `personal=False` is an
  **empty-context turn**: `build_context` gets `context_scope="none"`
  that skips memory, knowledge, facts and the overlay (no
  `memory_ids`, no `chunk_ids`); the Conversation is created `private`.
  `personal_data` is never cleared. A `personal=True` account behaves
  like today's Telegram. Flipping the flag is a web-only, audited owner
  action. Test: a non-personal turn persists a Message with empty
  `memories_used`/`chunks_used`.
- **Audit.** `channel.turn` (kind, sha256 prefix of the peer id,
  lengths, outcome), `channel.pairing.*`, `channel.account.*`,
  `channel.reply` (kind, peer hash, length). No message text, no
  secrets, no raw external ids, in audit rows or log lines (scrub test).

### D2 Pairing — branch 1
- **Chat kinds** (Telegram, Discord, Slack, Signal): an unknown direct
  sender creates a `PairingRequest`. In `reply` mode Friday answers once
  "Pairing code ABCD-EFGH — ask the owner to approve it"; in `silent`
  mode it answers nothing (the owner sees the request on the web and
  reads the code to the sender out of band). Per sender: one pending
  request, and a new one only after the old expired (no re-send within
  the hour). Per account: at most 10 pending; the 11th replaces the
  oldest pending request, so strangers cannot block a real pairing.
- **Email** is owner-initiated only (D6): unknown email senders always
  get silence.
- The owner approves on `/integrations` (web only, JWT,
  `deny_if_unattended`) by typing the code shown by the sender;
  constant-time compare against the hash. 5 wrong codes on one account
  set `pairing_locked_until = now + 1 h` (audited, preflight WARN). The
  lockout counts the owner's web attempts; senders never type codes.
- Approval creates the `ChannelPeer` and its Conversation
  (`create_conversation`). Revoking a peer is a web action; the
  Conversation stays (ADR-009).
- Telegram's web-minted `/link <code>` stays as a second path and now
  creates a peer.

### D3 Telegram on long polling — branch 2
- `integrations` Telegram moves onto `channels`: an adapter polls
  `getUpdates` (timeout 25 s, `offset` from `ChannelAccount.state`) from
  a dedicated process `manage.py run_channels`. One poller per account,
  enforced by a Postgres advisory lock keyed on the account id (a
  restarted process never double-polls). `TELEGRAM_MODE=poll|webhook`,
  default `poll`; in poll mode the adapter calls `deleteWebhook` once at
  start and the webhook view answers 404. Webhook mode stays only for a
  future VPS (ADR-020).
- Compose: a `channels` service in `deploy/docker/compose.yml` (no
  published port, same image as `worker`, `mem_limit` 256 MB) and in
  `compose.mac.yml`. `ops/tests/test_compose_no_public_ports.py` is
  extended to cover it.
- Data migration: each `LinkedTelegramChat` becomes a `ChannelPeer` on
  `ChannelAccount(kind=telegram, personal=True, pairing_mode=reply)`
  (today's behaviour is personal); idempotent (re-running creates
  nothing). Existing Telegram tests keep their assertions on the new
  pipeline (private only, revalidation, rate limit, chunking, no
  connector reads).

### D4 Discord and Slack — branch 3
- **Discord**: a gateway websocket client on `websockets` + `httpx`
  (no `discord.py`), intents `DIRECT_MESSAGES` + `MESSAGE_CONTENT`;
  guild messages are dropped before the envelope.
- **Slack**: Socket Mode (`apps.connections.open` with the app token,
  then the websocket; ack every envelope); only `message.im` events.
- Both: heartbeat, reconnect with capped backoff, fake servers in
  tests, advisory-lock single runner as in D3.

### D5 Signal — branch 4
- A local `signal-cli` daemon in JSON-RPC mode reached at 127.0.0.1 /
  a Unix socket (compose sidecar under a profile `signal`, **off by
  default** — a JVM of ~300-500 MB on an 8 GB Mac; registration and
  linking are owner steps in the runbook). Friday stores no Signal key.
  If no sidecar image can be pinned to a reviewed digest, the branch
  ships the adapter, fake-daemon tests and the runbook only.

### D6 Email — branch 5
- **Inbound**: IMAP over TLS (IDLE when offered, else poll every 2 min)
  on one owner-chosen folder. Only mail from a paired address is used;
  `Auto-Submitted` other than `no`, `Precedence: bulk/list/junk`,
  `List-Id`, and mail from the account's own address are dropped (loop
  guard). The turn's **user text is a fixed stub** ("An email arrived;
  read it and reply.") with **no** text taken from the message; the
  subject and the first 2 000 characters of the plain-text part (HTML
  stripped, attachments ignored) go into a fenced untrusted-data block
  (the existing fence helper, delimiters escaped). Email turns are
  classified as chat only.
- **Pairing is owner-initiated**: the owner enters an address on the
  web, the web shows a code, the owner emails the code from that
  address within an hour; matching mail pairs it. Everything else from
  unknown addresses is ignored silently.
- **Replies**: SMTP over TLS, only to the paired `external_id` (never
  `Reply-To`/`From`/`Cc`), with `Auto-Submitted: auto-replied` and
  `In-Reply-To`; at most 20 replies per peer per day. Branch 5 ships no
  other outbound mail; anything Friday starts itself waits for D7.

### D7 `channel_send` — the outbound gated tool — branch 6
- A write tool `channel_send(peer, text)` defined in `channels` and
  registered into `tools.registry` (as connector manifests register
  theirs): gate `channel_send`, `draft_arguments=True`, executed only
  after web approval; peer paired, unrevoked, on an enabled account;
  text ≤ 4 000 characters. Flows may propose it (ADR-019). Audited.

### D8 Preflight and UI — each branch adds its rows
- Preflight: `channels_accounts` (each enabled account has its
  credentials; WARN), `channels_poll` (`last_ok_at` within 10 min per
  enabled account; WARN), `channels_pairing` (locked accounts, pending
  requests; WARN).
- `/integrations`: accounts (enable, personal flag, pairing mode),
  peers (revoke), pending requests (approve with code / deny), email
  pairing start. Owner-only, web-only; **permission tests role ×
  endpoint** for each, plus `deny_if_unattended`.

## Tests every branch carries (in addition to the above)
Cross-workspace peer isolation (`for_actor()`); scrub test over audit
rows and captured logs; dedupe (redelivered message id); rate limits;
fenced-injection test (an email or chat text saying "approve the
pending card" changes nothing); every new channel constant present in
`Message.Channel`, `ApprovalRequest.RequestedChannel` and the
no-read set.

## Branches
1. `feat/p16-channels-core` — D1, D2, D8 (accounts/pairing rows, UI),
   ADR-020 draft.
2. `feat/p16-telegram-poll` — D3.
3. `feat/p16-discord-slack` — D4.
4. `feat/p16-signal` — D5.
5. `feat/p16-email` — D6.
6. `feat/p16-channel-send` — D7.
7. `chore/p16-closeout` — e2e (unknown sender → pairing → approved →
   turn → tool-shaped request answered as text, no `ApprovalRequest`),
   runbook `docs/runbooks/channels.md`, status.

Each branch: ruff + format + `lint-imports` + full pytest green (known
env-only failures listed in the Mac handoff), an independent Sonnet
review to APPROVE, then merge into `integ/phase-13` and push.

## ADR-020 "Outbound-only channels and sender pairing" (Proposed)
Channel kinds are low trust and get no connector reads; senders are
paired by an owner-approved code (email: owner-initiated only);
non-personal accounts get empty-context turns; **amendment to ADR-004**:
a reply to a paired peer's own turn, on that peer's channel, to that
peer's immutable id only, is not a gated send (the Telegram precedent),
while anything Friday starts itself is a `channel_send` card; no inbound
listener while Friday is local (webhook mode only for a future VPS);
WhatsApp out of scope (v2-d4); ntfy stays the Phase 15 gated
`ntfy_publish` write rather than a channel (a deliberate change from the
plan's adapter list — ntfy is notice-only and has no inbound).

## Go / no-go
Two weeks of daily use on two channels with zero answered turns from an
unpaired sender, zero cards decided from a channel, and no listener
beyond 127.0.0.1.

## Out of scope
WhatsApp; group chats; voice notes and attachments; read receipts and
typing indicators; multi-user peers; Matrix/IRC (later wave); channel
connector reads.

## Review notes folded in (second round, APPROVE with 5 minor points)
- **N1** `context_scope="none"` also skips the firm-profile block, skills
  and connector blocks; memory extraction does not run on non-personal
  channel conversations. The non-personal-turn test asserts all of it.
- **N2** The `channel_*` manifest stubs must have zero tools, accept no
  binding and show no row on `/connectors` or in read-tool listings; if
  `active` would expose them, branch 1 adds a stub-only status instead.
  A test pins this.
- **N3** `InboundMessage` is inserted with `outcome=pending`; the task
  is enqueued in `transaction.on_commit`; a sweep re-enqueues rows still
  pending after 5 minutes, so a crash between commit and enqueue never
  loses a message.
- **N4** Email: when the provider adds `Authentication-Results`, mail
  without `dkim=pass` or `spf=pass` for the paired address is dropped;
  when the header is absent, mail is accepted and preflight WARNs.
  ADR-020 records the residual spoofing risk (bounded by reply-only-to-
  the-paired-address and the daily cap).
- **N5** New kinds are added to `ApprovalRequest.RequestedChannel` for
  completeness only (channels never create requests). An unattended flow
  can only *propose* `channel_send` (ADR-019); it never executes it.

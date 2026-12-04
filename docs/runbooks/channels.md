# Runbook — Channels (Phase 16, ADR-020)

Friday reaches the owner's chat apps by **dialing out** only: nothing listens
beyond 127.0.0.1. Each channel kind is low trust (chat only, no connector
read, never a card). The `channels` compose service runs
`manage.py run_channels`, which polls every enabled account and only stores
and enqueues each message; the worker runs the turn and sends the reply.
Later branches add Signal and email sections here.

## Telegram (Phase 16 branch 2, D3)

Telegram uses Bot API long polling (`getUpdates`, 25 s) from the `channels`
service. `TELEGRAM_MODE=poll` is the default: the poller deletes any old
webhook once at start and `/api/v1/integrations/telegram/webhook` answers
404. (`TELEGRAM_MODE=webhook` is only for a future VPS deployment; then run
`manage.py register_telegram_webhook <https-base-url>` with
`TELEGRAM_WEBHOOK_SECRET` set, and nothing polls.)

### Owner steps

1. **Create the bot.** In Telegram, talk to @BotFather → `/newbot` → copy
   the token. Never paste it into chat with Friday or into a file in the
   repository.
2. **Store the token in the vault.** On `/connectors` → credentials, add a
   credential for the connector `channel_telegram`, name `bot_token`, kind
   `bearer`, value = the BotFather token (`FRIDAY_CREDENTIAL_KEY` must be
   set). The env var `TELEGRAM_BOT_TOKEN` is only a fallback when the vault
   holds no token; it serves one account (one bot per account: two
   accounts polling the same bot steal each other's updates).
3. **Enable the account.** On `/integrations` → channels, create the
   Telegram account (if there is none) and turn **enabled** on. Choose
   **personal** only if Telegram turns may see your memory and knowledge;
   off means empty-context turns in private conversations. Telegram's
   pairing mode defaults to `reply`.
4. **Start the poller** (if the stack is not up already):
   `docker compose -f deploy/docker/compose.yml up -d channels`
   (the Mac server stack `make up-mac-server` includes it). It has no port
   and a 256 MB memory limit.
5. **Pair your chat** — either path:
   - **Pairing code:** message the bot; it answers "Pairing code
     ABCD-EFGH". On `/integrations` → pending requests, approve it by
     typing that code.
   - **Link code:** on the web, mint a Telegram link code and send
     `/link <code>` to the bot within 10 minutes (personal workspace only).
6. **Check.** `manage.py preflight` → `channels_accounts` PASS (token
   present) and `channels_poll` PASS (a poll succeeded within 10 minutes).
   A WARN shows a closed code such as `credential_missing`, `auth_failed`
   (wrong or revoked token), `conflict` (another poller or a webhook holds
   the bot) or `timeout`/`network`; never a token or message text.

### Operations

- **Unlink / revoke:** "unlink" on the web or revoke the peer on
  `/integrations`; the conversation stays (ADR-009).
- **Rotate the token:** `/revoke` it in @BotFather, rotate the
  `channel_telegram/bot_token` credential; the poller picks it up on its
  next poll (no restart).
- **Stop Telegram:** turn the account's **enabled** off (the poller skips
  it), or `docker compose stop channels`.
- **One poller per account** is enforced by a Postgres advisory lock: a
  second `channels` container simply skips locked accounts. On an error the
  account backs off exponentially (2 s … 5 min) and `last_error` holds the
  code.
- **Migration from MVP 9:** existing Telegram links became paired peers on
  a Telegram account (enabled, personal, `reply`) in their personal
  workspace; links in a company workspace were not migrated (channels are
  personal-only).

## Discord and Slack (Phase 16 branch 3, D4)

Both keep a websocket open from the `channels` service: the Discord
gateway (`gateway.discord.gg`) and Slack Socket Mode
(`wss-primary.slack.com`). The poller keeps **one session thread per
enabled account**, holding the account's Postgres advisory lock for the
whole connection (a second `channels` container shows `locked` and waits);
a dropped connection reconnects with the same backoff (2 s … 5 min), and a
Discord session resumes where it stopped. Only direct messages from people
become turns: guild/channel messages, bot posts and edits are dropped before
anything is stored. Both kinds default to `silent` pairing: the owner sees
the code on `/integrations` and checks the sender out of band.

### Discord — owner steps

1. **Create the application.** <https://discord.com/developers/applications>
   → New Application → **Bot**: reset/copy the token. Under **Privileged
   Gateway Intents** turn on **Message Content Intent** (the adapter asks
   for `DIRECT_MESSAGES` + `MESSAGE_CONTENT` only; without it the gateway
   closes with `intents_disallowed`). Turn **Public Bot** off.
2. **Reach the bot.** A DM needs a shared server: invite the bot to a
   private server of yours (OAuth2 → URL Generator → scope `bot`, no
   permissions needed), then message it directly. Server messages are
   ignored.
3. **Store the token.** `/connectors` → credentials: connector
   `channel_discord`, name `bot_token`, kind `bearer`. There is no env
   fallback.
4. **Enable the account** on `/integrations` → channels (kind Discord);
   choose **personal** only if Discord turns may see your memory.
5. **Pair.** DM the bot; approve the pending request on `/integrations`
   with the code shown there (silent mode) after checking the display name.
6. **Check.** `manage.py preflight` → `channels_poll` PASS (the session
   stamps `last_ok_at` on READY and heartbeat ACKs). WARN codes:
   `credential_missing`, `auth_failed` (bad token), `intents_disallowed`
   (Message Content Intent off), `heartbeat_timeout`/`network`/`timeout`.

### Slack — owner steps

1. **Create the app.** <https://api.slack.com/apps> → Create New App (from
   scratch) in your workspace.
2. **Enable Socket Mode** (Settings → Socket Mode) and create the
   **app-level token** with scope `connections:write` (`xapp-…`).
3. **Bot scopes** (OAuth & Permissions): `im:history`, `im:read`,
   `im:write`, `chat:write`. **Event Subscriptions** → on → subscribe to
   bot event `message.im`. **App Home** → Messages Tab on, "Allow users to
   send messages" on. Install to the workspace and copy the **bot token**
   (`xoxb-…`).
4. **Store both tokens.** `/connectors` → credentials, connector
   `channel_slack`: `app_token` (the `xapp-…`) and `bot_token` (the
   `xoxb-…`), kind `bearer`.
5. **Enable the account** on `/integrations` → channels (kind Slack).
6. **Pair.** DM the app from Slack; approve on `/integrations`. The peer id
   is `team:user`.
7. **Check.** `channels_poll` PASS (stamped on `hello` and acked
   envelopes). WARN codes: `credential_missing`, `auth_failed`
   (`invalid_auth`, revoked token, missing scope), `bad_response`,
   `timeout`, `network`.

### Operations

- **Rotate a token:** rotate the credential on `/connectors`; the next
  session (after a reconnect, or disable/enable the account) uses it.
- **Stop one channel:** turn the account's **enabled** off — the poller
  stops its session within one loop (≤ 15 s) and releases the lock. When
  a Telegram account is enabled too, its 25 s long poll runs in the same
  loop and can add up to 25 s before the session is told to stop.
- **Reconnects:** a reconnect Slack or Discord asks for after a healthy
  session (READY / hello seen) is immediate; one before that is backed off
  like an error, so a disconnect storm never hot-loops. On shutdown the
  poller waits at most 5 s in total for all sessions.
- **Rate limits:** a reply answered 429 waits the provider's
  `Retry-After` once (at most 5 s) and retries once; a second 429 is
  `rate_limited` (audited on `channel.reply`).
- **Memory:** one thread, one socket and one database connection per
  account inside the 256 MB `channels` process; messages over 1 MiB close
  the connection.

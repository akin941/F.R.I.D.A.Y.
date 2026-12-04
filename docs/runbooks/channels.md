# Runbook — Channels (Phase 16, ADR-020)

Friday reaches the owner's chat apps by **dialing out** only: nothing listens
beyond 127.0.0.1. Each channel kind is low trust (chat only, no connector
read, never a card). The `channels` compose service runs
`manage.py run_channels`, which polls every enabled account and only stores
and enqueues each message; the worker runs the turn and sends the reply.
Later branches add Discord, Slack, Signal and email sections here.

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

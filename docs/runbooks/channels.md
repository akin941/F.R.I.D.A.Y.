# Runbook — Channels (Phase 16, ADR-020)

Phase 16 is complete (2026-12-05): Telegram, Discord, Slack, Signal and
email reach Friday, and `channel_send` lets Friday start a message on a
chat channel behind an approval card. Phase 20 (2026-12-11, ADR-024) added
email `channel_send` and IMAP IDLE. This runbook covers all of it.

> **Phase 19 (ADR-023):** `make preflight` / `manage.py preflight` now
> calls only local and fake provider rows; every cloud provider row prints
> `WARN  provider:<name>  owner step: cloud call skipped` (never a go/no-go
> failure). A step below that needs a cloud row's PASS runs
> `make preflight-owner` (owner only, on a terminal: `FRIDAY_OWNER_PROBE=1`
> plus a typed `yes`).

Friday reaches the owner's chat apps by **dialing out** only: nothing listens
beyond 127.0.0.1. Each channel kind is low trust (chat only, no connector
read, never a card). The `channels` compose service runs
`manage.py run_channels`, which polls every enabled account and only stores
and enqueues each message; the worker runs the turn and sends the reply.

The rules every channel shares:

- **Pairing.** A sender nobody paired is never answered beyond one pairing
  notice (`reply` mode) or nothing at all (`silent` mode; email always
  silent). The owner approves a pending request on `/integrations` by
  typing its code; 5 wrong codes lock the account's pairing for an hour.
- **No cards from a channel.** A tool- or task-shaped message is answered
  as text ("send this from the web chat…"); approving or rejecting a card
  is refused on every channel kind. Only the web decides.
- **Personal flag.** Off (the default for new accounts) means empty-context
  turns (no memory, knowledge, facts or profile) in private conversations;
  on means the turn sees the personal workspace like the web chat.
- **Audit.** `channel.turn`, `channel.reply`, `channel.pairing.*`,
  `channel.account.*`, `channel.send` — kind, a peer hash, lengths and
  outcomes; never message text, a secret or a raw provider id.

## Owner steps at a glance

| Channel | Secret (vault, `/connectors` → credentials) | Process | Pairing default | Details |
|---|---|---|---|---|
| Telegram | `channel_telegram/bot_token` (env `TELEGRAM_BOT_TOKEN` fallback) | `channels` long poll | `reply` | [Telegram](#telegram-phase-16-branch-2-d3) |
| Discord | `channel_discord/bot_token` (Message Content Intent on) | `channels` gateway session | `silent` | [Discord](#discord--owner-steps) |
| Slack | `channel_slack/app_token` + `bot_token` (Socket Mode) | `channels` Socket Mode session | `silent` | [Slack](#slack--owner-steps) |
| Signal | none (Friday's own number, `signal-cli` linked device; `SIGNAL_CLI_IMAGE`, `SIGNAL_CLI_URL`, `SIGNAL_ACCOUNT`) | `signal-cli` sidecar (profile `signal`) + `channels` | `silent` | [Signal](#signal-phase-16-branch-4-d5) |
| Email | `channel_email/imap_password` + `smtp_password` (app password) | `channels` IMAP IDLE session (`idle: auto`, Phase 20) or poll every 2 min | owner-initiated only | [Email](#email-phase-16-branch-5-d6) |

For every channel: store the secret, create and **enable** the account on
`/integrations` → channels (choose **personal** deliberately), make sure
the `channels` service runs, pair your own sender, then run
`manage.py preflight` and expect the four rows below to PASS.

## Preflight rows

| Row | PASS | WARN means |
|---|---|---|
| `channels_accounts` | every enabled account has its credentials (Telegram may use the env fallback; Signal's daemon settings are set and allowed; email's settings form is complete) | `<kind>:<name>` missing — store it on `/connectors`; `signal=not_configured`/`daemon_url_refused`/`account_missing`; `email:settings` |
| `channels_poll` | every enabled account reported success (`last_ok_at`) within 10 minutes | `<kind>=<last_error>` — a closed code (see each channel's WARN codes and the streaming codes below), or `never`/`stale` |
| `channels_pairing` | no account locked, no request pending | pairing locked after 5 wrong codes (an hour), or requests waiting on `/integrations` |
| `channels_email_auth` | no enabled email account accepted mail without `Authentication-Results` | the provider stamped no header on accepted mail: the sender could not be checked (N4) |
| `channels_email_idle` | each enabled email account is `idle` (IMAP IDLE, Phase 20 D7) or polled: `idle off` (the owner's choice) or `server has no IDLE, polling` (re-tried after 24 h) | `email@…=<last_error>`: three sessions in a row failed before IDLE was confirmed, so the account polls every 2 minutes for up to 1 h (`idle_refused`, `server_bye`, `line_too_long`, `unexpected_response`, `timeout`, `closed`, or a connection code) |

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
- **Session codes** (`last_error`, shown by `channels_poll`) for a
  Discord or Slack session that ended: `reconnect` (the provider asked for
  a reconnect before the session became healthy — backed off like an
  error), `stopped` (the session ended without the runner asking),
  `session_expired` / `invalid_session` (Discord dropped the session; the
  next one starts fresh), `intents_invalid` / `intents_disallowed`,
  `heartbeat_timeout`, `closed` (the server closed the socket),
  `handshake_refused`, `protocol_error`, `too_large` (a frame over 1 MiB),
  `tls_failed`, `bad_url`, `bad_response`, `rate_limited`, `refused`,
  `timeout`, `network`, `credential_missing` / `auth_failed`, and
  `internal_error` (the session crashed; the log line names only the
  exception class). Each backs off 2 s … 5 min; a session that served
  (READY / hello) clears the backoff.
- **Rate limits:** a reply answered 429 waits the provider's
  `Retry-After` once (at most 5 s) and retries once; a second 429 is
  `rate_limited` (audited on `channel.reply`).
- **Memory:** one thread, one socket and one database connection per
  account inside the 256 MB `channels` process; messages over 1 MiB close
  the connection.

## Signal (Phase 16 branch 4, D5)

Friday never talks to Signal's servers and stores no Signal key. Friday
needs **its own Signal account** (a second number, e.g. on a spare phone):
messages you send from your own account's devices reach a linked device
only as sync messages, which are dropped, so "Note to Self" can never be a
turn. The owner runs `signal-cli` as a **linked secondary device** of that
Friday account in the `signal-cli` compose sidecar (profile `signal`, off by
default: a JVM of ~300-500 MB, capped at 512 MB). The daemon runs as
`daemon --http 0.0.0.0:8080 --receive-mode manual` inside its container; it
publishes **no port**, and only the `channels` and `worker` services reach
it over the internal `signal` network. The `channels` poller asks it for
messages with the JSON-RPC `receive` method (a 10-second wait, the same
loop, lock and backoff as Telegram); the worker replies with `send` to the
peer's UUID. Only direct text messages become turns: group messages, your
own other devices' sync messages, receipts, typing, reactions, deletes,
stories, edits and calls are dropped before anything is stored. A sender
is known by their Signal **UUID**, never their phone number; no number
reaches a peer row, an audit row or a log line. Pairing defaults to
`silent`.

### Owner steps

1. **Pin the image.** Choose a `signal-cli` container image whose
   entrypoint is `signal-cli` (the project's own published image; a native
   build uses less memory than the JVM one), review it, pull it once and
   read its digest:
   `docker image inspect --format '{{index .RepoDigests 0}}' <image>` and
   `docker image inspect --format '{{json .Config.Entrypoint}}' <image>`.
   Put the digest reference in `deploy/docker/.env`:
   `SIGNAL_CLI_IMAGE=<repo>@sha256:<digest>`. Until it is set the service
   has no image and `--profile signal` refuses to start (no reviewed digest
   could be verified when this branch was written, so the repository pins
   none). Re-pin the same way to upgrade.
2. **Link signal-cli as a secondary device of Friday's account** (one
   time; the phone holding Friday's number stays the primary; the keys stay in
   the `signal-cli-data` volume, which no Friday service mounts):
   `docker compose -f deploy/docker/compose.yml --profile signal run --rm
   signal-cli --config /var/lib/signal-cli link -n Friday`.
   It prints a `sgnl://linkdevice?...` URI and waits. In a second terminal
   render it as a QR code (`brew install qrencode`, then
   `qrencode -t ansiutf8 '<the sgnl:// URI>'`), and scan it in the Signal
   app on the phone holding Friday's number → Settings → Linked devices →
   Link new device. The
   command ends once linked. Never paste the URI anywhere else: it grants
   the device.
3. **Set the daemon settings** in `deploy/docker/.env`:
   `SIGNAL_CLI_URL=http://signal-cli:8080` and `SIGNAL_ACCOUNT=+<Friday's
   number>` (E.164; the account the daemon was linked as). Only
   `http://` on `127.0.0.1`, `::1`, `localhost` or the compose host
   `signal-cli` is accepted; any other host is refused
   (`daemon_url_refused`) and nothing is sent.
4. **Start the profile** and reload the two clients:
   `docker compose -f deploy/docker/compose.yml --profile signal up -d
   signal-cli` then `docker compose -f deploy/docker/compose.yml up -d
   channels worker`.
5. **Enable the account.** On `/integrations` → channels, create the
   Signal account, turn **enabled** on and choose **personal** as for
   Telegram (off = empty-context turns).
6. **Pair.** From your own Signal account, message Friday's number. You
   get no answer (`silent`); `/integrations` → pending requests shows the
   request with its code and your profile name; approve it by typing that
   code. Switch the account to `reply` if senders should receive the code
   instead.
7. **Check.** `manage.py preflight` → `channels_accounts` PASS (the daemon
   settings are set and allowed; a WARN names `not_configured`,
   `daemon_url_refused` or `account_missing`) and `channels_poll` PASS
   (a `receive` succeeded within 10 minutes; a WARN shows `network` when
   the sidecar is down, `unsupported` when it is not in manual receive
   mode, `refused`/`timeout` otherwise). Never a number or message text.

### Operations

- **Stop Signal:** turn the account's **enabled** off, or
  `docker compose -f deploy/docker/compose.yml stop signal-cli` (the poll
  then backs off with `network`). The profile stays off after a reboot
  unless started again.
- **Unlink:** remove "Friday" under Linked devices in the Signal app; to
  wipe the local keys too, `docker volume rm friday_signal-cli-data` with
  the sidecar stopped (only after unlinking).
- **Residual:** signal-cli acknowledges messages to Signal when `receive`
  returns them, so a crash right after that response loses the
  not-yet-stored messages of that batch (at most 10); a message that fails
  to store is logged (`internal_error`) and the rest are kept. Nothing is
  processed twice. A long reply whose later piece fails stops there (the
  `channel.reply` audit row shows the code) and is not retried, so earlier
  pieces are never repeated.

## Email (Phase 16 branch 5, D6)

The `channels` service checks one IMAP folder every **2 minutes** (polling)
and replies over SMTP. **Phase 20 (ADR-024 decision 6):** when the server
offers IMAP IDLE (RFC 2177) and the account's **IDLE** select is `auto`
(the default), the service instead keeps one session to the folder and
fetches new mail within seconds of the server's `EXISTS` (and at least every
10 minutes); a server without IDLE, three early session failures (1 h) or
`idle: off` mean polling as before (preflight `channels_email_idle`; owner
check in `docs/runbooks/flows-channels-v2-1.md` §2.7). Both connections are TLS only, with
certificate and host-name checks: IMAP over implicit TLS (`IMAP4_SSL`),
SMTP over implicit TLS (465) or STARTTLS (587) that must be offered and must
succeed; there is no plaintext fallback. The folder is opened **read-only**
and fetched with `BODY.PEEK`: nothing is marked read, moved or deleted.

What Friday does with a mail:

- **Only paired addresses are read.** Everything else is dropped before it
  is stored and gets silence (never a pairing notice). Also dropped (loop
  guard): `Auto-Submitted` other than `no`, `Precedence: bulk/list/junk`,
  any `List-Id`, and mail from Friday's own address.
- **Sender check (N4).** When the provider stamped `Authentication-Results`,
  the mail needs `dkim=pass` or `spf=pass` for the sender's domain (a
  subdomain counts), else it is dropped and audited as
  `channel.email.auth_failed`. Only the provider's own header is read: the
  topmost one, or the one whose authserv-id you set as `authserv_id` (for
  Gmail `mx.google.com`). When the header is absent the mail is accepted and
  preflight `channels_email_auth` WARNs: a forged From of a paired address
  could then start a turn (bounded: the reply goes to the paired address,
  never to the forger, at most 20 a day).
- **A turn is chat only.** The user text is a fixed stub; the subject and
  the first 2 000 characters of the text part (HTML stripped; attachments
  never read) go into the prompt as fenced untrusted data. A mail can never
  create or decide a card, run a tool or read a connector.
- **Replies** go only to the paired address (never `Reply-To`, `From` or
  `Cc` of the mail), with `Auto-Submitted: auto-replied`, `In-Reply-To` and
  `Re: <subject>`; at most **20 per peer per day** (a suppressed one is
  audited as `channel.reply` outcome `daily_cap`). Since Phase 20 the only
  other mail Friday sends is a `channel_send` card you approved (below).
- **Old mail is never answered.** The first poll, a new UIDVALIDITY and any
  settings change start at the folder's current end.

### Owner steps

1. **App password.** Turn on two-step verification at your mail provider
   and create an app password for Friday (Gmail: Google Account → Security
   → App passwords; Fastmail/iCloud: their app-password page). Use a
   dedicated address or a dedicated folder: Friday answers paired senders
   in that folder.
2. **Choose the folder.** Create a folder (for example `Friday`) and a
   provider filter that moves mail from your own addresses into it, or use
   `INBOX` of a dedicated address. ASCII folder names only.
3. **Store the passwords.** `/connectors` → credentials, connector
   `channel_email`: `imap_password` and `smtp_password` (often the same app
   password), kind `api_key`. Never put them in the settings form or a
   file.
4. **Settings.** On `/integrations` → channels, add the E-posta account and
   fill in IMAP host/port (993), user name, Friday's address, folder, SMTP
   host/port and security (465 SSL/TLS or 587 STARTTLS); optionally
   `authserv_id` via the API. Hosts must be DNS names with only public
   addresses (no IP literal, no LAN or loopback server): the passwords are
   sent there, and each connection dials the address resolved at that
   moment, with TLS checked against the name. Save, then turn **enabled**
   on. Choose
   **personal** only if mail turns may see your memory.
5. **Pair an address.** Under the account, enter the address you will
   write from and press **E-posta eşleşmesi başlat**. The code (e.g.
   `ABCD-EFGH`) is shown **once**. Within an hour, mail it **from that
   address** to Friday's address, in the subject or the first line. The
   next poll pairs it (nothing is mailed back; the address appears under
   paired senders). Five mails from that address carrying a wrong code
   expire that request (start a new one); a mail with no code in it counts
   for nothing. An email request cannot be
   approved by typing its code on the web; "İptal et" cancels it.
6. **Check.** `manage.py preflight` → `channels_accounts` PASS (passwords
   and settings present; `email@…:settings` means the form is incomplete),
   `channels_poll` PASS, `channels_email_auth` PASS. WARN codes:
   `not_configured`, `credential_missing`, `auth_failed` (wrong app
   password), `folder_missing`, `tls_failed`, `tls_unavailable` (SMTP
   offered no STARTTLS), `timeout`, `network`.

### Operations

- **Rotate a password:** rotate the `channel_email` credential; the next
  poll or reply uses it.
- **Change folder or server:** save the settings again; the cursor resets
  to the new folder's end (no backlog is answered).
- **Stop email:** turn the account's **enabled** off; revoke a paired
  address on `/integrations` (its conversation stays).

## Messages Friday starts itself — `channel_send` (Phase 16 branch 6, D7)

A reply to a contact's own message goes out directly. Anything Friday
**starts** on a channel is a `channel_send` card on `/approvals`.

- **Who proposes it:** the web chat ("Ayşe'ye Telegram'dan yaz: …" — the
  router fills `peer` from your paired, enabled contacts) or a flow's
  approval step (`{"kind": "approval", "tool": "channel_send", "args":
  {"peer": "<peer UUID, dashed, lowercase>", "text": "…"}}`; the peer must be a
  literal, the text may come from earlier steps). A message sent to Friday
  over a channel never creates the card — it only answers as text.
- **Deciding:** only on the web, only by you (the owner who paired the
  contact). The card shows the channel kind, the contact's name, whether
  the account is personal and the whole message. Approving sends it once.
- **Email contacts (Phase 20 D6, ADR-024 decision 6):** the card may carry
  an optional one-line `subject` (at most 120 characters after control and
  line-break characters are removed; default `Friday`), shown as "Konu"
  on the card. Approving sends a **new** message (not a reply) to the
  paired address only: `Auto-Submitted: auto-generated`, no Cc/Bcc/
  Reply-To, text only, over the same TLS-only SMTP settings as replies. It
  is not saved to the mailbox's Sent folder: the card and the
  `channel.send` audit row are the record. A send that meets the contact's
  reply still going out stays `pending` and the recovery scan sends it
  about a minute later (once).
- **Refusals (closed codes on the card):** `peer_unavailable` (unknown,
  revoked or no longer eligible), `account_disabled`, `unsupported_kind`
  (no kind today), `subject_not_supported` (a subject for a non-email
  contact), `subject_encoded_word` (an email subject containing `=?`), `rate_limited` (more than `CHANNEL_SEND_PER_PEER_PER_DAY`,
  default 20, per contact per 24 h, or for email more than
  `CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY`, default 10, per email account
  per 24 h), `snapshot_changed`, `no_adapter`. A contact revoked or an account turned
  off after the card was made: approving ends it `failed`, nothing sent.
- **Failures:** an adapter error ends `failed` with its code (`timeout`,
  `auth_failed`, …); an unexpected error or a lost worker ends
  `unknown_outcome`. **`unknown_outcome` does not mean "not delivered"**:
  the message may well have arrived — check the chat with that contact
  before proposing it again. Nothing is ever re-sent automatically; a new
  attempt is a new card. A long message whose later piece fails may arrive
  partly.
- **The router only drafts a contact you named:** the web chat drafts the
  card only when the contact's name (as paired) appears in your own
  message; otherwise Friday asks which contact and makes no draft. A
  message sent to Friday over a channel drafts nothing.
- **Audit:** `channel.send` rows (kind, peer hash, length, outcome, code);
  the text and the contact's provider id are never logged or audited.
- **Recovery scan:** `channels.tasks.sweep_channel_sends` (every minute)
  re-publishes approved sends whose dispatch was lost and moves a send
  stuck `running` for 10 minutes to `unknown_outcome`.

## Known limits

Added by the Phase 20 closeout (`chore/p20-closeout`); the Phase 20 owner
steps (email sends, the IDLE check) and the go/no-go table are in
`docs/runbooks/flows-channels-v2-1.md`.

- **No listener.** Every channel dials out; provider webhooks (and so
  channel events for flows) need a public listener and are not built.
- **Email:** one folder per account, polled every 2 minutes or watched with
  IMAP IDLE (one folder; multi-folder IDLE is deferred); a server that never
  pushes `EXISTS` is caught by the 10-minute safety fetch. Mail Friday
  starts (`channel_send`) is text only, one recipient (the paired
  address), at most 10 per email account a day, and is not saved to the
  Sent folder; HTML mail, attachments and replying to a thread Friday did
  not receive are not supported. Live checks against your mail server are
  your step.
- **Every send is decided once on the web** and never retried; an
  `unknown_outcome` may have arrived.
- **Not supported:** group chats, attachments and voice notes on any kind,
  Matrix/IRC, WhatsApp (out of scope), connector reads over a channel.

# ADR-020: Outbound-Only Channels and Sender Pairing

## Status
Proposed 2026-12-04 — drafted with Phase 16 branch 1
(`feat/p16-channels-core`) from the approved brief
(`docs/prompts/phase-16-channels/brief.md`, owner decisions v2-d3
"outbound-only channels while Friday is local" and v2-d4 "no WhatsApp").
Becomes Accepted on the owner's review after the Phase 16 closeout.
**Amends ADR-004** (decision 4 below) and **extends ADR-010 decision 4**
(decision 2 below). Builds on ADR-001, ADR-003, ADR-009, ADR-015, ADR-016
and ADR-019.

## Context
The owner wants to reach Friday from the chat apps already in use
(Telegram, Discord, Slack, Signal, email), the way OpenClaw and Hermes
do. Today only Telegram exists (MVP 9), over a **public webhook**, with a
web-minted `/link` code, relaying the owner's turns through the web chat's
pipeline and sending replies directly. Friday runs on the owner's Mac: no
port may be opened beyond 127.0.0.1, and a chat app is an
attacker-reachable surface (anyone can message a bot). Every channel must
therefore stay low trust without weakening the approval gate, workspace
scoping or the personal-data rules.

## Decision
1. **Channel kinds are low trust.** `telegram`, `discord`, `slack`,
   `signal` and `email` are low-trust constants in `core.channels`,
   `Message.Channel` and `ApprovalRequest.RequestedChannel`. A channel turn
   may chat and propose **as text**; it never creates or decides an
   `ApprovalRequest` (drafting stays limited to `web` / `node_voice`;
   `approvals.services` refuses every non-web channel for a decision).
   The kinds are in `ApprovalRequest.RequestedChannel` for completeness
   only.
2. **No connector reads on a channel** (ADR-010 decision 4 extended). Every
   kind is in `tools.registry.NO_READ_CHANNELS`, refused at read-tool
   registration, at listing and at execution. This is a deliberate
   narrowing of the plan's "a channel may read" to "a channel may chat".
3. **Senders are paired by an owner-approved code.** An unknown direct
   sender on a chat kind creates a `PairingRequest` with an 8-character
   code from an unambiguous alphabet (only its sha256 is stored, except
   on a `silent` account where the web shows it to the owner until the
   request is decided or its hour ends). In `reply` mode Friday answers
   once with the code (at most `CHANNEL_PAIRING_NOTICES_PER_HOUR` notices
   per account); in `silent` mode nothing. **In silent mode the code check
   adds nothing** — the owner copies the code the web shows — so approval
   rests on the owner recognising the sender by its display name and
   confirming out of band; only `reply` mode proves the approver saw what
   the sender was sent. The
   owner approves on `/integrations` (web, JWT device session, owner only,
   denied inside unattended runs) by typing the code; the compare is
   constant time; five wrong codes lock approvals on that account for an
   hour. One pending request per sender, at most ten per account (the
   eleventh replaces the oldest); a sender the owner denied waits an hour
   before a new request (an expired or replaced one may ask again at
   once). Unknown senders have their own hourly budget per account
   (`CHANNEL_STRANGER_PER_HOUR`), so a stranger flood never spends the
   paired peers' budget; a notice suppressed by the cap is audited. When the owner turns an
   account's `personal` flag off, every peer moves to a new private
   conversation (the old one stays), so no earlier full-context history
   reaches an empty-context turn. **Email pairing is owner-initiated only**:
   the owner starts it on the web and mails the shown code from that
   address; every other unknown email sender gets silence. Telegram's
   web-minted `/link` code stays as a second path. A revoked peer is
   silenced; its conversation stays (ADR-009).
4. **Amendment to ADR-004 — replies are not gated sends.** A reply to a
   paired peer's own turn, on that peer's channel, to that peer's
   immutable provider id only (never a `Reply-To`, `From` or `Cc`), is not
   an external send that needs a card — the MVP 9 Telegram precedent. Any
   message Friday **starts itself** on a channel is a `channel_send` write
   behind the approval gate, decided over the web; an unattended flow may
   only propose it (ADR-019), never execute it.
   **`channel_send` (Phase 16 D7, branch 6)** — defined in
   `channels.send` and registered into `tools.registry` at startup (gate
   `channel_send`, `draft_arguments`, `destination_fields={"peer"}` so a
   flow names the recipient only as a literal). Arguments: `peer` (a
   `ChannelPeer` UUID, dashed form) and `text` (1–4 000 characters). The
   card is refused unless the peer is reached through `for_actor()` in the
   card's workspace, belongs to the proposing owner, is paired, unrevoked
   and still eligible, on an enabled account of a supported kind and under
   `CHANNEL_SEND_PER_PEER_PER_DAY` (default 20). The request-time count
   covers only sends already claimed in the last 24 h — pending cards are
   not counted, so more cards than the cap may wait; the send-time check
   (under a lock on the peer) is authoritative and ends the excess
   `rate_limited`. The router drafts the card only on a web turn, only for
   a contact whose display name appears in the owner's own message (a
   `tools.home_ports` draft check; otherwise it asks which contact); a
   channel turn drafts no arguments and sees no contact list. The decision dialog shows kind, the peer's display, the account's
   personal flag and the whole text — never the external id. Only the
   peer's own user approves (another admin: 403). A peer revoked, an
   account disabled or a snapshot changed since the proposal ends the
   `ChannelSend` `failed` with a closed code (`peer_unavailable`,
   `account_disabled`, `snapshot_changed`) and nothing is sent. Delivery
   is the kind's adapter `send` (it chunks), once, never retried
   (`SendFailed` → `failed` with the adapter's code; anything else or a
   lost worker → `unknown_outcome`); the send itself is denied inside any
   unattended run. Audited `channel.send` (kind, peer hash, length,
   outcome, code). Email is refused (`unsupported_kind`): it stays
   reply-only (D6's SMTP path answers a peer's own mail, marked
   `Auto-Submitted: auto-replied`); a started email would need its own
   path and decision. Non-personal accounts are allowed: it
   is an owner-approved send.
5. **Non-personal accounts get empty-context turns.** A `ChannelAccount`
   carries the owner's `personal` flag (default off, flipped only over the
   web, audited). Off: the turn's context scope is `none` — no memory, fact,
   overlay, core block, knowledge chunk, firm profile, skill or connector
   block reaches the prompt, only the conversation's own history — and the
   conversation is `private`, so no memory extraction runs on it.
   `Conversation.personal_data` is never cleared by a channel.
6. **No inbound listener while Friday is local.** Every adapter dials out
   (Telegram long polling, the Discord gateway, Slack Socket Mode, a local
   `signal-cli` daemon on 127.0.0.1, IMAP). Adapters only normalise to an
   envelope, store a DB-unique dedupe row and enqueue the turn after
   commit; a sweep re-enqueues rows left pending. Telegram's webhook mode
   remains only for a future VPS deployment. One `manage.py run_channels`
   process runs every receive side: a pollable kind (Telegram) is polled
   under a per-account Postgres advisory lock taken for each poll; a
   **streaming** kind (the Discord gateway, Slack Socket Mode — Phase 16
   branch 3) gets one session thread per account that takes the same lock
   on its own database connection and **holds it for the websocket's whole
   life**, so there is still exactly one connection per account. The
   cursor rule is the same for both: a provider cursor (Telegram's offset,
   the Discord resume sequence, the Slack envelope ack) moves only after
   the dedupe row committed, so a crash redelivers and the dedupe row
   drops the copy. Sessions stamp `last_ok_at` (at most once a minute) for
   the `channels_poll` preflight row and reconnect with the polls' capped
   backoff. The websocket client is the already-pinned `wsproto`, not a new
   library. **Email** (Phase 16 branch 5) is a pollable kind checked every
   2 minutes (IMAP over TLS, one read-only folder; no IDLE, which Python
   3.12's `imaplib` lacks — *amended by ADR-024 decision 6: an email
   account now keeps an outbound IMAP IDLE session when the server offers
   it, polling as here otherwise*); its cursor is `(UIDVALIDITY, last UID)` and a
   first poll or a renumbered folder starts at the folder's end, so old
   mail is never answered. An email turn's user text is a fixed stub and
   the mail's subject and body excerpt reach the model only as a fenced
   `inbound_message` block of a chat-only turn.
7. **Audit without content.** `channel.turn`, `channel.reply`,
   `channel.pairing.*`, `channel.account.*` and `channel.peer.*` rows carry
   the kind, a peer hash (the 12-hex prefix of an HMAC-SHA256 over the
   account and peer ids, keyed from `SECRET_KEY`), lengths, flags and
   outcomes — never message text, secrets or raw external ids; log lines
   follow the same rule. Channel secrets live in the credential vault
   under vault-only `channel_<kind>` stub manifests (no tools, never
   bindable, hidden from `/connectors`).
8. **Out of scope.** WhatsApp (v2-d4); group chats; attachments and voice
   notes; Matrix/IRC (a later wave). **ntfy stays the Phase 15 gated
   `ntfy_publish` write** rather than a channel — a deliberate change from
   the plan's adapter list: ntfy is notice-only and has no inbound.

## Residual risks
- **Email spoofing.** A forged `From` of a paired address could start a
  turn. When the provider adds `Authentication-Results`, mail without
  `dkim=pass` or `spf=pass` for the paired address is dropped; when the
  header is absent the mail is accepted and preflight WARNs. The damage
  is bounded: a reply goes only to the paired address (never to the
  forger), email turns are chat-only with the message body in a fenced
  untrusted-data block, a non-personal account sees no workspace data, and
  replies are capped per peer per day. The domain match is relaxed
  alignment **without a public suffix list** (no new dependency): a
  `dkim`/`spf` pass counts when its domain equals the sender's, or one is
  a subdomain of the other (never a single label). So a pass for
  `co.uk` would "align" with `me@example.co.uk`; nobody but the registry
  can sign for a public suffix, so this needs a compromised registry or a
  provider that stamps such a result, and it is accepted as residual.
  Only the receiving provider's own header is read (the topmost one, or
  the owner's configured `authserv_id`, compared case-insensitively).
- **Email hosts.** The IMAP/SMTP hosts the owner enters receive the vault
  passwords, so each must be a DNS name whose every address is public
  (the HTTP executor's SSRF guard), checked when saved and resolved again
  at connect time, where the adapter dials the pinned address with TLS
  SNI and certificate checks on the name (no DNS rebinding).
- **A compromised chat account of the owner** can chat as the owner: on a
  `personal` account it sees what a Telegram turn sees today. It can never
  read a connector, decide a card or reach another workspace; the owner
  revokes the peer on the web.
- **Signal at-most-once window.** The local `signal-cli` daemon
  (Phase 16 D5; reached on loopback or as the compose-internal service
  `signal-cli`, never a public host) acknowledges a message to Signal when
  Friday's `receive` call returns it; there is no cursor to rewind, so a
  process crash between that response and the last dedupe row's commit
  loses the not-yet-stored messages of that one batch — at most 10
  (`RECEIVE_MAX_MESSAGES`). An error storing one envelope is logged as a
  closed code and the rest of the batch is still stored. Nothing is
  processed twice. A multi-chunk reply stops at the first failing chunk
  and is never retried (as on every channel), so a peer may see a
  truncated reply but never a repeated one.
- **Provider metadata.** Message text transits the chat provider; the
  owner chooses which providers to enable.

## Consequences
- A new kernel app `channels` (models, pipeline, pairing, owner endpoints,
  preflight rows `channels_accounts`, `channels_poll`, `channels_pairing`).
  It may import `core`, `workspaces`, `accounts`, `audit`, `assistant`,
  `tools` and `connectors.credentials`; never `approvals`, `agents` or
  `flows`. `assistant`, `approvals`, `agents`, `tools`, `connectors` and
  `flows` never import it (import-linter).
- Telegram moves from the public webhook to long polling under `channels`
  (Phase 16 branch 2); existing links become peers. `integrations` keeps
  the web-minted `/link` code and the webhook-mode view and therefore
  imports `channels` (registering `/link` as a channel command); `channels`
  never imports `integrations` (import-linter).
- Go/no-go: two weeks of daily use on two channels with zero answered
  turns from an unpaired sender, zero cards decided from a channel, and no
  listener beyond 127.0.0.1.

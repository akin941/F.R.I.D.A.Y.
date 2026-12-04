# `channel_email` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/channel_email.py`, version `1`
- **Kind:** `native` — **vault-only stub** (status `stub`, Phase 16 D1 / N2)
- **Status:** stub — no tools, no binding, no row on `/connectors`
- **Data class:** `personal`
- **Workspace types:** personal
- **Read channels:** none (channel kinds never read a connector, ADR-020)

## Purpose
Not a connector. The E-posta channel of the `channels` app (Phase 16,
`docs/prompts/phase-16-channels/brief.md`) keeps its secrets in the
credential vault, which only accepts manifest names; this stub is that name.
Nothing is registered in `tools.registry` for it.

## Tools
None.

## Credentials
- `imap_password`, `smtp_password` — the IMAP and SMTP passwords (host, user and port are non-secret account state).
- Stored and rotated only by the owner over the web, personal workspace
  only (Phase 15 D2); decrypted only inside the channel adapter's own call.

## Sandbox and network
- The adapter (`backend/channels/adapters/mail.py`, Phase 16 branch 5, D6)
  dials out only (ADR-020); nothing listens beyond 127.0.0.1.
- **Hosts:** the owner's own IMAP and SMTP servers, entered as non-secret
  account settings on `/integrations` (`ChannelAccount.state["email"]`:
  IMAP host/port, user, own address, folder, SMTP host/port/security,
  optional `authserv_id`). No other host is contacted.
- **Transport:** TLS only with the default SSL context (certificate and
  host-name checks): IMAP over implicit TLS; SMTP over implicit TLS or
  STARTTLS that must be offered and must succeed. No plaintext path.
- **IMAP:** one folder, opened read-only, fetched with `BODY.PEEK` (first
  256 KiB per message), polled every 2 minutes by `manage.py run_channels`.
  Nothing is marked read, moved or deleted.
- **SMTP:** replies to a paired address's own mail only (to that address,
  never `Reply-To`/`From`/`Cc`), `Auto-Submitted: auto-replied`, at most 20
  per peer per day. `send` without a reply context is refused
  (`reply_only`): mail Friday starts itself waits for the gated
  `channel_send` (D7).
- **Inbound trust:** only paired addresses (or an address with a pending
  owner-started pairing) are stored; loop-guard and N4
  (`Authentication-Results`) drops before storage; the subject and body
  reach the model only as a fenced untrusted-data block of a chat-only
  turn.
- **Hygiene:** no address, subject, body or password in an audit row, log
  line or exception; failures are closed codes. Tests use injected fake
  IMAP/SMTP factories; under `CHANNELS_BLOCK_NETWORK` the defaults refuse
  to dial.

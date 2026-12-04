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
- The adapter dials out only (ADR-020); nothing listens beyond 127.0.0.1.
  The adapter itself lands in a later Phase 16 branch.

# `channel_signal` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/channel_signal.py`, version `1`
- **Kind:** `native` — **vault-only stub** (status `stub`, Phase 16 D1 / N2)
- **Status:** stub — no tools, no binding, no row on `/connectors`
- **Data class:** `personal`
- **Workspace types:** personal
- **Read channels:** none (channel kinds never read a connector, ADR-020)

## Purpose
Not a connector. The Signal channel of the `channels` app (Phase 16,
`docs/prompts/phase-16-channels/brief.md`) keeps its secrets in the
credential vault, which only accepts manifest names; this stub is that name.
Nothing is registered in `tools.registry` for it.

## Tools
None.

## Credentials
- none — none: the local `signal-cli` daemon holds the Signal account; Friday stores no Signal key.
- Stored and rotated only by the owner over the web, personal workspace
  only (Phase 15 D2); decrypted only inside the channel adapter's own call.

## Sandbox and network
- The adapter (`backend/channels/adapters/signal.py`, Phase 16 branch 4,
  D5) dials out only (ADR-020); nothing listens beyond 127.0.0.1.
- **Local daemon, no public host.** The adapter speaks JSON-RPC
  (`receive`, `send`) to `signal-cli daemon --http --receive-mode manual`
  at `SIGNAL_CLI_URL`, which must be `http://` on `127.0.0.1`, `::1`,
  `localhost` or the compose service `signal-cli` — no credentials, path,
  query or fragment; any other host is refused (`daemon_url_refused`)
  before a request. No redirects are followed; proxy env vars are ignored.
  Friday never contacts Signal's servers itself.
- **The sidecar** (`deploy/docker/compose.yml` service `signal-cli`,
  profile `signal`, off by default): no published port; read-only root,
  every capability dropped, no new privileges, 512 MB; reachable only over
  the internal `signal` network (members: `channels`, `worker`), with its
  own `signal-egress` network to Signal. The linked device's keys live in
  the `signal-cli-data` volume, mounted by the sidecar alone. The image is
  the owner's digest-pinned `SIGNAL_CLI_IMAGE` (empty by default: the
  profile refuses to start unpinned); `ops/tests/test_compose_no_public_ports.py`
  pins all of it.
- **Identity.** signal-cli is linked as a secondary device of Friday's own
  Signal account (a second number), never the owner's. Senders are keyed
  by their ACI UUID; phone numbers are never stored, audited or logged
  (`SIGNAL_ACCOUNT` goes only into the daemon call). Direct text messages
  only; group, sync, receipt, typing, reaction, delete, story, edit and
  call envelopes are dropped before anything is stored.
- Owner steps: `docs/runbooks/channels.md` § Signal.

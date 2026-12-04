# Phase 15 — Connector SDK and catalogue (brief)

Status: written 2026-12-04 after Phase 14 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 15). Integration
branch: `integ/phase-13` (the owner renames it). Everything stays local:
outbound HTTPS from the backend to the listed public APIs only, nothing
new listens anywhere.

## Goal
More of the owner's world reachable by chat and by flows (n8n's breadth),
without widening Friday's rules: every connector is a reviewed manifest
(ADR-010), reads are bounded and audited, writes go through the approval
gate (ADR-004), secrets live in env or in an encrypted vault and never
reach a prompt, a payload, an audit row or a log line.

## Decisions
- **D1 Flow reads (opt-in per read).** `connectors.manifest.ToolPolicy`
  gains `flow_read: bool = False` (reads only, sync only). A flow-read
  policy registers with `channels = manifest.read_channels | {flow}`;
  `checked_arguments` accepts the `flow` channel only for such a policy
  (and only through `tools.registry.run_read_tool`'s allowlisted flow
  context, ADR-019 decision 5). Its registry spec keeps `scope_fields =
  None`: **every argument is a scope field** (fail closed), so an
  approvable flow writes them literally (or `{{ now }}`). A widened
  connector is a reviewed commit (governance rule 1): the manifest, its
  twin's tool table ("flow" column) and tests change together. First
  opt-ins: GitHub reads (repo named literally; the per-call `classify`
  still applies), Google `calendar_agenda` and `mail_search` (query
  literal), Home Assistant `ha_states`. Not opted in: `mail_read` (its
  message id would come from data), async reads, every write.
- **D2 Credential vault.** `core.crypto` (moved from `flows.schedule`):
  Fernet with `FRIDAY_CREDENTIAL_KEY`, `encrypt`/`decrypt`,
  `CredentialKeyMissing`. New model `connectors.Credential`
  (workspace-scoped, `name` `[a-z][a-z0-9_]{0,63}` unique per workspace,
  `kind` `api_key|bearer|basic`, `ciphertext`, `hint` = last 4
  characters, `created_by`, `created_at`, `rotated_at`, `last_used_at`,
  `disabled_at`). Owner over the web only: create (value write-only),
  list (never the value or ciphertext), rotate, disable/enable (ADR-009:
  disabling is the reversible delete; a disabled credential's ciphertext
  is wiped by the retention sweep `TRASH_RETENTION_DAYS` later, an early
  wipe is the gated `purge_trash`-style request — not in v1). Audited
  `connector.credential_*` without values. Values are decrypted only
  inside a connector call, never logged, never returned. OAuth2 is a
  later branch (Google keeps `connect_google`).
- **D3 Declarative HTTP connector.** A new manifest kind `http`: an
  `HttpManifest` (code, reviewed) with `base_url` (https; one host), an
  optional `credential` (a vault name + scheme: `bearer`, `header:<Name>`,
  `query:<param>`), and operations (`name`, Friday description, method
  `GET` for reads, a path template with typed segments, a query mapping,
  a strict DRF argument serializer, a **response projection** — the
  fields kept, by dotted path, lists capped — and a byte cap). The
  executor (`connectors.http_client`): `httpx` with a timeout, no
  redirects followed across hosts, response size counted off the wire,
  JSON only (RSS: D5), **SSRF guard** — the host is resolved and every
  address must be public (no private, loopback, link-local, multicast,
  reserved, IPv4-mapped private), checked again at connect time (pinned
  resolution), with a per-manifest loopback allowlist reserved for local
  services (none in v1). Results go through the existing read pipeline
  (scrub, size cap, fence, `connector.read` audit, `classify`). Writes
  (`POST`) are not in v1.
- **D4 Catalogue wave 1 (keyless).** Each = manifest + `docs/mcp/<name>.md`
  + an allowlist row + fake-server tests, all `flow_read` sync reads,
  firm data class unless noted:
  - `weather` (Open-Meteo forecast + geocoding; latitude/longitude or a
    place name; no key),
  - `hacker_news` (official Firebase API: top/new/best story ids → the
    first N items' title, url, score, time),
  - `wikipedia` (REST `page/summary` per language: title, extract, url),
  - `feeds` (RSS/Atom): the feed URL is **not** an argument; the owner
    lists feeds by name on `/connectors` (`connectors.Feed`, owner web,
    URL validated against D3's SSRF guard on save and on every fetch);
    the read names a feed; parsed with `defusedxml`; items' title, link,
    published, summary (truncated).
- **D5 Catalogue wave 2 (keyed, owner steps).** Todoist, Notion, ntfy
  (gated post), GitHub notifications — each needs the owner's token in
  the vault; built after D2/D3 with fake-server tests, enabled by the
  owner.
- **D6 App-event triggers.** Deferred to a later branch: a flow trigger
  `{"kind": "poll", ...}` over a flow-read with a delta baseline.
- **D7 UI.** `/connectors` gains a "Kimlik bilgileri" panel (create,
  rotate, disable — the value is a password field, never shown again)
  and a "Beslemeler" panel (feeds); each manifest row shows which reads
  flows may use unattended.
- **D8 Preflight.** `connectors_credentials` (key set, every enabled
  credential decryptable), `connectors_http` (each http manifest's host
  resolves public; no call made).
- **D9 Tests.** Fake HTTP servers only (no real outbound call in CI);
  SSRF table tests (private/loopback/link-local/IPv6/mapped, DNS
  rebinding between resolve and connect, redirect to a private host);
  permission matrix for every new endpoint; a flow e2e reading two
  catalogue connectors unattended.

## Branches
1. `feat/p15-flow-reads` — D1.
2. `feat/p15-credential-vault` — D2 (+ `/connectors` credentials panel).
3. `feat/p15-http-connector` — D3 (kind, executor, SSRF guard).
4. `feat/p15-catalogue-keyless` — D4 (weather, Hacker News, Wikipedia,
   feeds).
5. `feat/p15-catalogue-keyed` — D5 (owner tokens).
6. `chore/p15-closeout` — D8, runbook `connectors-catalogue.md`.

## Go/no-go
Five catalogue reads used by real flows for two weeks; zero SSRF or
credential findings in the review and the audit.

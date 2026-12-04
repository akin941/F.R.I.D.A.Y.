# Phase 15 — Connector SDK and catalogue (brief)

Status: written 2026-12-04 after Phase 14 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 15); revised the same
day after an independent review (REVISE: 3 major, 13 further points).
Integration branch: `integ/phase-13` (the owner renames it). Everything
stays local: outbound HTTPS from the backend to the listed public hosts
only; nothing new listens anywhere.

## Goal
More of the owner's world reachable by chat and by flows (n8n's breadth),
without widening Friday's rules: every connector is a reviewed manifest
(ADR-010), reads are bounded and audited, writes go through the approval
gate (ADR-004), secrets live in env or in an encrypted vault and never
reach a prompt, a payload, an audit row, a URL or a log line.

## Decisions

### D1 Flow reads (opt-in per read) — branch 1
- `connectors.manifest.ToolPolicy.flow_read: bool = False`.
  `validate_manifest` refuses it on writes, on async reads, and on a
  manifest whose `read_channels` already contain `flow`. A flow-read
  policy registers with `channels = manifest.read_channels | {flow}`.
- **The unattended guard.** `perform_read` (and the async/task read
  paths) call `deny_if_unattended("connector_read", subject=policy.name)`
  instead of the subject-less call. `flows.approval.allowlist_effects`
  derives `("connector_read", name)` from every stored `read_tool` entry
  (derived, not stored: the allowlist and its hash do not change;
  `drifted`/`spec_fingerprint` already cover the tool through its
  `read_tool` entry — the registry spec carries the flow channel, so
  opting a read in or out changes its fingerprint and drifts approved
  versions, as it should).
- **Defence in depth.** `checked_arguments` accepts `flow` only for a
  `flow_read` policy **and** only while `core.unattended.current()`
  holds `("read_tool", name)`; every other read path passes its own
  channel and is unchanged.
- **Every argument is a scope field.** The registry spec keeps
  `scope_fields = None` (fail closed): an approvable flow writes every
  argument of a connector read literally (or `{{ now }}`), including
  `limit`/`days`. Consequence, intended: a flow cannot feed one read's
  output into another read's arguments unattended. Owner-set flow
  variables (ADR-019) stay deferred.
- **Personal data.** A personal-class result (Google, Home Assistant, a
  GitHub read `classify`-ed personal) may flow into later steps: every
  `llm` step already runs `personal_data=True` (local providers only);
  `notify` writes only to the run's own messages (no outbound sink
  exists in v1); the engine does not need the per-call data class.
- **First opt-ins:** GitHub reads, Google `calendar_agenda` and
  `mail_search`, Home Assistant `ha_states`. Not: `mail_read` (its id
  would come from data), async reads, every write. Each twin's tool
  table gains a "flow" column; `/connectors` shows which reads flows may
  use. Tests: a flow reading GitHub, Google and Home Assistant (fake
  servers) unattended succeeds; the same read outside an approved
  allowlist, over `flow` without a run, or of a non-opted read, is
  denied and audited; a non-connector read tool with the same name in an
  allowlist does not unlock `perform_read` (name-collision test).

### D2 Credential vault — branch 2
- **`core.crypto`** (reads `django.conf.settings` only): `MultiFernet`
  over `FRIDAY_CREDENTIAL_KEY` (+ optional
  `FRIDAY_CREDENTIAL_KEY_PREVIOUS` for rotation), `encrypt`, `decrypt`,
  `CredentialKeyMissing`; `manage.py rotate_credential_key` re-encrypts
  every stored ciphertext (credentials and flow webhook secrets) under
  the current key. `flows.schedule` keeps thin re-exports; its preflight
  row stays.
- **`connectors.Credential`**: workspace-scoped, **personal workspaces
  only in v1**; `connector` (the manifest name the value may be sent to;
  a manifest can only use credentials bound to its own name), `name`
  `[a-z][a-z0-9_]{0,63}` unique per (workspace, connector) among all
  rows including trashed ones, `kind` `api_key|bearer|basic` (`basic` =
  `user:password`), `ciphertext`, `hint` (last 4 characters only when
  the value is ≥ 16 characters, else empty), `created_by`, `created_at`,
  `rotated_at`, `last_used_at` (a DB write on the read path, coalesced to
  once a minute), `deleted_at`.
- **ADR-009.** Deleting is the trash move (`deleted_at`; the credential
  is unusable at once); it is listed on `/trash` for restore only and
  the retention sweep deletes the row `TRASH_RETENTION_DAYS` later. An
  immediate owner overwrite is "Yenile" (rotate) with a throwaway value.
  No early gated purge in v1.
- Owner over the web only (permission matrix: owner web 200; assistant,
  agents, PATs, node, node voice, Telegram, a company member, anonymous
  refused). Create and rotate take the value write-only; list and detail
  never return the value or ciphertext. Audited `connector.credential_*`
  without values. Decrypted only inside the HTTP executor (D3), never in
  a Celery argument, `repr`, exception or log; the decrypted value is
  scrubbed from the response text before the read pipeline.
- Preflight `connectors_credentials` (key set; every live credential
  decrypts) ships in this branch.

### D3 Declarative HTTP connector — branch 3
- **Implemented as** a declarative bridge for `native` manifests
  (`connectors/bridges/http.py`, `HttpBridge(OPERATIONS)`) rather than a
  separate manifest kind: the native dispatch, pin beat and read pipeline
  are reused unchanged (ADR-010 amendment 2026-12-04).
- **Governance.** A new manifest kind `http` (an ADR-010 amendment and a
  `mcp-governance.md` section in this branch; the twin template gains:
  hosts, outbound fields, User-Agent, licence/terms, rate limit,
  credential names).
- **Manifest.** Operations, each with: a host (a fixed name, or a host
  template whose only parameter is a closed enum, e.g. `lang` from a
  fixed list), a path template whose segments are typed, percent-encoded
  and never dot segments, a query mapping, a strict DRF serializer, a
  response projection (dotted paths kept, lists capped), a byte cap, an
  optional bounded **fanout** (a list read then at most N item reads,
  N ≤ 30, one deadline), an optional credential (`bearer` or
  `header:<Name>`; no query-string credentials in v1). The pin of an
  operation is the sha256 of its declared shape (host, templates, query,
  projection, caps), checked at boot like native bridges; enable and
  health make no network call.
- **Executor (`connectors.http_client`).** `httpx` with `trust_env=False`
  (no proxy env), `Accept-Encoding: identity`, a per-request timeout and
  a total wall-clock deadline per call, response bytes counted while
  streaming (cap), content-type allowlist (`application/json`, `+json`;
  feeds: the XML types), JSON depth/size caps, a configurable
  `FRIDAY_HTTP_USER_AGENT` (default `FridayOS/1.0 (self-hosted personal
  assistant)`; the owner may add a contact — never the owner's name or
  email by default), no cookies, no Referer. Redirects: not followed,
  except same-host https redirects for a fixed-host operation (at most 2,
  the guard re-run on each hop; Wikipedia's canonical-title 302) and
  feeds (D4).
- **SSRF guard.** Refuse IP-literal hosts, userinfo and ports other than
  443. Resolve once; every address must be `ipaddress.is_global` after
  unwrapping IPv4-mapped, NAT64 (64:ff9b::/96), 6to4 and Teredo; then
  connect to the validated IP literal with the original `Host` header and
  `sni_hostname` set (certificate checked against the hostname), so DNS
  rebinding between check and connect is impossible. No loopback
  allowlist in v1.
- **Rate limits and cache.** Per manifest: a token bucket and a
  concurrency cap (Redis), `429`/`Retry-After` honoured (fails the read
  `rate_limited`), and a short TTL cache keyed on (operation, argument
  hash) for public, credential-less operations only. Buckets and the
  cache are per manifest (shared across workspaces: public data only).
- Preflight `connectors_http` (each http manifest's fixed hosts resolve
  to global addresses; no request made) ships in this branch.

### D4 Catalogue wave 1 (keyless) — branch 4
Each: manifest + twin + allowlist row + fake-server tests, sync,
`flow_read`.
- `weather` (Open-Meteo forecast and geocoding hosts; **personal
  workspaces only**: a home place is personal data sent to a third
  party; coordinates rounded to 2 decimals; non-commercial terms and
  CC BY 4.0 attribution noted in the twin and the result).
- All four bind to personal workspaces only in v1 (D6).
- `hacker_news` (Algolia `front_page`/search: one request; title, url,
  points, time; capped).
- `wikipedia` (`<lang>.wikipedia.org` REST `page/summary`, `lang` a
  closed list; Wikimedia User-Agent policy; CC BY-SA attribution with
  the result).
- `feeds` (RSS/Atom): the URL is never an argument; the owner lists
  feeds by name (`connectors.Feed`, owner web, personal workspaces; the
  ADR-009 trash move on delete, like credentials). A separate executor
  mode: https only, at most 3 redirects, the SSRF guard on every hop,
  no IP literals or userinfo, a URL that later resolves private fails
  closed and is audited; `defusedxml` (pinned in `pyproject.toml`; no
  DTD, no entities); size and item caps; summaries stripped of HTML.
- The flow e2e reads two catalogue connectors unattended.

### D5 Catalogue wave 2 (keyed) — branches 5–6
- Branch 5 `feat/p15-http-writes`: gated `POST` operations (gate name,
  renderer, `destination_fields`, execution record, precondition), the
  connector write pipeline reused.
- Branch 6 `feat/p15-catalogue-keyed`: Todoist, Notion (reads, gated
  writes), ntfy (gated post; the topic is a vault secret), GitHub
  notifications — each needs the owner's token in the vault (owner
  steps); fake-server tests.

### D6 Deferred
App-event triggers (`{"kind": "poll"}` over a flow read with a delta
baseline); OAuth2 helper; HTTP connectors in company workspaces.

### D7 Go/no-go
Five catalogue reads used by real flows for two weeks, counted from
`connector.read` audit rows carrying a `flowrun:` request id (ADR-019
decision 9); zero SSRF or credential findings in the review and audit.

## Status (2026-12-04)
**Complete.** Branches 1 (flow reads), 2 (vault), 3 (HTTP bridge), 4
(weather, Hacker News, Wikipedia), 4b (`feat/p15-feeds`), 5 (HTTP
writes), 6 (`feat/p15-ntfy`), 6b (`feat/p15-catalogue-keyed`: Todoist,
Notion) and 7 (`chore/p15-closeout`: keyed-flow e2e, `connectors_keyed`
preflight row, runbook) are merged on `integ/phase-13` after independent
review; runbook `docs/runbooks/connectors-catalogue.md`. ntfy's topic is
an approved card argument, not a vault secret (the owner sees it on every
card). GitHub notifications stay with the existing `github` connector.
D7 (two weeks of real flow reads) is the owner's go/no-go.

## Branches
1. `feat/p15-flow-reads` — D1.
2. `feat/p15-credential-vault` — D2 (+ the `/connectors` credentials panel, preflight row).
3. `feat/p15-http-connector` — D3 (kind, executor, guard, ADR-010 amendment, preflight row).
4. `feat/p15-catalogue-keyless` — D4.
5. `feat/p15-http-writes` — D5 first half.
6. `feat/p15-catalogue-keyed` — D5 second half.
7. `chore/p15-closeout` — runbook `connectors-catalogue.md`, e2e sweep.

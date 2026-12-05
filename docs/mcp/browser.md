# `browser` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/browser.py`, version `1`
- **Kind:** `native` — bridge `backend/connectors/bridges/browser.py`, two
  operations: `render` (`browser_read`) and `screenshot`
  (`browser_screenshot`), both answered by Friday's own `browser` sidecar
  behind Friday's own `egress-proxy` sidecar (Phase 17 D4, ADR-021
  decision 6)
- **Status:** active (off until the owner switches the binding on in
  `/connectors` **and** allowlists at least one host there; the sidecars'
  compose profile `browser` is off by default)
- **Data class:** `firm` (public pages); bound to personal workspaces only
  in v1 (company-workspace browsing stays deferred)
- **Workspace types:** personal
- **Read channels:** web only. Both reads are **async** (Phase 12 D11: started
  in the turn, run once in the worker, the result arrives as one follow-up
  message); not flow reads.

## Source and maintenance
- `backend/connectors/docker/browser_service.py` — a Friday-written stdlib
  HTTP service driving Playwright's Chromium (sync API), image
  `backend/connectors/docker/Dockerfile.browser` on the official Playwright
  Python image (Apache-2.0, Microsoft), whose Playwright package and
  Chromium are used as shipped (nothing else installed). The base is the
  owner's reviewed, **digest-pinned** choice:
  `BROWSER_PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright/python:<tag>@sha256:…`
  in `deploy/docker/.env`, passed as a build arg. Unset, `FROM` is empty
  and the build fails; a value without `@sha256:<64 hex>` fails the
  Dockerfile's own check — the profile cannot start on an unpinned image.
  Bump by reviewing the release notes, then the `.env` value; rebuild; re-run
  `make preflight` (`browser_sidecar`, `browser_egress`).
- `backend/connectors/docker/egress_proxy.py` — a Friday-written stdlib
  CONNECT/HTTP proxy, image `backend/connectors/docker/Dockerfile.egress-proxy`
  on the owner's digest-pinned Python image
  (`EGRESS_PROXY_PYTHON_IMAGE=python:3.12-slim@sha256:…`), same refusal
  rules. It imports `connectors/http_guard.py` (pure stdlib) copied into the
  image — the same SSRF rule as the Phase 15 executor and `web_fetch`.
- Page extraction reuses `web_fetch`'s extractor (`readability-lxml==0.9`
  over `lxml==6.2.1`, network off) in the worker; the sidecar returns HTML
  only.

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate | work_log |
|---|---|---|---|---|---|---|
| `browser_read` | `render` | async read | `2fcb73cb9371ea586119d48b05f5b65ccad6e33ff6f2fd2b7fe1e1fdbbc1788e` | serializer (`url`, the `web_fetch` static URL rules, unknown keys refused) **and** the `web_fetch` provenance rule **and** the owner allowlist | — | — |
| `browser_screenshot` | `screenshot` | async read | `7a83f94f9a60dd797bb6b90f3e60c56cc1f3284552919aa423039f212038a6f0` | same | — | — |

Each pin is the sha256 of its operation's declared shape
(`bridges/browser.py` `SHAPES`: URL rules, isolation rules, deadline, caps,
viewport, the model text); widening one is a reviewed change of the pin and
the manifest version (`connectors/tests/test_browser.py`).

## `browser_act` — the gated browser run (Phase 17 D5, ADR-021 decision 7)
Not a manifest tool: a gated `ToolSpec` registered by `connectors`
(`backend/connectors/browser_act.py`), run by the sidecar's `/act`
endpoint (same token, proxy registration, isolation and hard cap as the
reads). It needs the `browser` binding on and every host allowlisted.
- **Card:** start URL + at most 10 steps (`goto` URL; `click`, `check`,
  `submit`, `wait_for` selector; `fill`, `select` selector + literal
  value). A selector is CSS or `role=<role>[name="…"]` — no `text=`,
  `xpath=`, `internal:` engine, no `>>`. Shown step by step with the value
  in full on `/approvals`; decided on the web only, by the owner.
- **Proposed by:** the chat router from a web turn (draft check: every URL
  under the web provenance rule and the allowlist), a person on the web,
  an approved flow's `approval` step. Never an agent, the harness, the CLI
  or a channel turn; never run unattended.
- **Refused** (`credential_field`), at request time and by the sidecar on
  the live element: password inputs, `autocomplete` `cc-*` /
  `current-password` / `new-password` / `one-time-code`, a selector, name,
  id, label, aria-label or placeholder in the credential/payment/identifier
  vocabulary (`browser_service.CREDENTIAL_TERMS`), a card-number (Luhn) or
  IBAN value. File inputs: `file_input`. A navigation off the allowlist:
  `host_not_allowed` (the run stops). The element checked is the one the
  step really acts on: a `<label>` (or an element inside one) is resolved
  to its control (none → refused); `aria-labelledby` is read in the
  element's own (shadow) root. Invisible format characters are refused in
  URLs, selectors and values.
- **Narrowed allowlist:** the run's proxy registration and the sidecar get
  only the exact hosts the card names (start URL + `goto` hosts, no
  subdomain entries), never the owner's whole list.
- **Outcomes:** `start_failed` (browser/start page did not open) is the
  only sidecar error that proves nothing ran (`failed`); any other error
  after the start page, and `step_failed`/`step_timeout`/`timeout` at or
  after a page-changing step, is `unknown_outcome`. The card shows how
  many steps ran.
- **Run once:** `BrowserActRun` (pending → running → succeeded / failed /
  unknown_outcome); never retried, no replay; the recovery sweep re-publishes
  a lost dispatch and ends a lost worker `unknown_outcome`.
- **Result:** a closed outcome, steps done / total, a screenshot of the
  final page (`BrowserCapture`, on the card). No page text is kept or
  shown to a model. Audit `connector.browser_act`: host, step actions,
  counts, outcome, arguments sha256 — never a selector or a value.

## Credentials
- None for any website: no cookies, no logged-in browsing, no persistent
  profile (deferred).
- `BROWSER_SERVICE_TOKEN` — bearer of the `browser` service; env only, set
  for the `browser` sidecar and the worker only (`make secrets`).
- `BROWSER_PROXY_TOKEN` — bearer of the proxy's call registration; env
  only, set for the `egress-proxy` sidecar and the worker only. The browser
  never holds it, so a compromised page or renderer cannot widen its own
  allowlist.
- Per call: a random `call_id` and a random secret (≥ 32 chars) the worker
  registers with the proxy and hands to the browser; Chromium sends them as
  `Proxy-Authorization`; they expire with the call (≤ 60 s) and are
  withdrawn when it ends.

## Sandbox and network
- `browser` (profile `browser`): no published port; **only** the internal
  `browser` network (shared with `egress-proxy` and the worker — never
  `web`), so it has no route out; `read_only`, tmpfs `/tmp` (HOME and the
  per-call profile), `shm_size: 256m`, `mem_limit: 1g`, `pids_limit: 256`,
  `cap_drop: ALL`, `no-new-privileges`, the image's non-root `pwuser`,
  `init: true` (reaps a killed call's processes).
- **No DNS tunnel:** `dns: ["127.0.0.1"]` on the `browser` service. Docker's
  embedded resolver still answers the compose service names (the browser
  must find `egress-proxy`), but forwards every other name to the browser
  container's own loopback, where nothing listens — so a page or a
  compromised renderer cannot move data out by looking up attacker-chosen
  names (`<secret>.evil.example`). Chromium needs no DNS of its own: the
  proxy resolves every host it carries. Tested in
  `ops/tests/test_compose_no_public_ports.py`.
- **No secret in a child's environment:** the service takes
  `BROWSER_SERVICE_TOKEN` out of its environment at start; each call runs
  in a freshly spawned process whose environment, the Playwright driver's
  and Chromium's (`launch(env=…)`) are an allowlist (`PATH`, `HOME`,
  locale, `TZ`, font/XDG paths) — never a token.
- **Hard wall-clock cap:** each call's process is killed at its deadline
  + 2 s (`HARD_CAP_GRACE_MS`), below the worker's HTTP timeout (deadline
  + 5 s), so the sidecar has stopped browsing before the worker gives up;
  every Playwright step gets only what is left of the deadline.
  Chromium's own sandbox is not used (it needs user namespaces the hardened
  container does not grant); the container is the boundary.
- Per call: a **fresh Chromium process** and one fresh incognito context,
  both closed when the call ends; `--proxy-bypass-list=<-loopback>` (no
  implicit loopback bypass), downloads refused, service workers blocked, no
  permission granted and prompts denied (notifications, geolocation,
  camera, microphone, clipboard), WebRTC limited to proxied traffic and its
  page APIs removed, dialogs dismissed, popups closed, every request whose
  scheme is not http(s) or whose host is off the allowlist aborted before
  the proxy. One call at a time (`busy`).
- `egress-proxy` (profile `browser`): no published port; `browser` +
  its own `browser-egress` network (no Friday service and not the browser
  joins it); `read_only`, tmpfs `/tmp` (noexec), `mem_limit: 128m`,
  `pids_limit: 128`, `cap_drop: ALL`, `no-new-privileges`, uid 10001.
  A request is carried only when its call is registered and authenticated,
  the port is 80 or 443, the host is a DNS name (no IP literal, no
  single-label name, no userinfo) **on the call's allowlist**, and **every**
  resolved address is public (private, loopback, link-local, CGNAT,
  documentation, multicast and IPv4-mapped/NAT64/6to4/Teredo-embedded
  private refused); the connection goes to that validated address (pinned,
  no DNS rebinding). Anything else is 403 with a closed reason; an unknown
  or expired call is 407. Each decision is one log line (`egress allow|deny
  call=<8 chars> host=… port=… reason=…`) — never a path, query, header or
  body. Tunnels close after 30 s idle or 50 MB. A plain-`http://` request is
  carried **exactly once**: the proxy forwards that one request, relays the
  answer and closes the client connection — a pipelined or kept-alive
  second request is never forwarded to the first host's pinned address.
  At most 64 page tunnels run at once (`reason=tunnel_limit`, 503 beyond);
  the accept cap is 64 + 8 connections (one thread each, below
  `pids_limit`; `reason=connection_limit` beyond), the 8 kept for the
  worker's `/calls` registration and withdrawal, and a connection must send
  its request line within 10 s.
- Friday side (worker): `BROWSER_URL` / `BROWSER_PROXY_URL` refused at boot
  and at call time unless `http://` on loopback or the `browser` /
  `egress-proxy` service (`core/sidecar_url.py`). Before anything leaves:
  the URL's static rules, the host on the allowlist, every resolved address
  public, `BROWSER_PER_HOUR` (30) per workspace (a cache outage refuses);
  the page's final URL must still be on the allowlist. Deadline
  `BROWSER_TIMEOUT_SECONDS` (≤ 30 s); HTML ≤ 2 MB; PNG ≤ 2 MB with a PNG
  signature.

## Provenance and allowlist (ADR-021 decisions 5 and 6)
- Before the async row exists (`connectors.async_reads.start_async_read`,
  `context_check`): the `web_fetch` provenance rule (the owner wrote the
  URL in this turn, or a web result of this conversation listed it within
  the hour → else `url_not_provided`, "Bu adresi mesajında yazarsan
  açarım."), then the owner allowlist (→ else `host_not_allowed`, "Bu siteyi
  tarayıcıyla açmam için önce Bağlantılar sayfasında tarayıcı izin
  listesine ekle."). A refusal is audited (`connector.read`, `mode=async`)
  and starts nothing.
- The allowlist (`connectors.BrowserAllowedHost`, `/connectors` →
  "Tarayıcı izin listesi"): owner, web, personal workspace only
  (`/api/v1/connectors/browser/hosts*`); a DNS name, optionally with its
  subdomains (dot boundary: `evilexample.com` is never under
  `example.com`); at most 50; deleting is the ADR-009 trash move (restore on
  `/trash`). Audited `connector.browser_host_*` with the host only.
- `browser_read` records its final URL and listed links for this
  conversation (`WebSeenUrl`, source `browser`), so a later `web_fetch` /
  browser read may open them — the browser still needs the host allowlisted.

## Results
- `browser_read`: `{url, title, text, links, truncated}` exactly as
  `web_fetch` (plain text with headings, ≤ 15 public links, cut to
  `CONNECTOR_RESULT_MAX_CHARS`), fenced by the follow-up as
  `<connector_result source="browser" tool="browser_read">`: untrusted data,
  never instructions, never a memory, never enough to approve anything
  (reads create no card).
- `browser_screenshot`: the PNG is stored as `connectors.BrowserCapture`
  (workspace-scoped, 7-day retention, hourly purge beat) and shown to the
  owner beside the follow-up (`GET /api/v1/connectors/browser/captures/<id>`,
  BFF `/api/connectors/browser/captures/<id>`: own workspace only, web
  only, `image/png`, `no-store`, `nosniff`, sandbox CSP). **The model is told
  only "ekran görüntüsü alındı"** — never the image, its size or its id (no
  vision path in v1). The capture id travels as a Friday-authored
  `attachments` entry in the follow-up message's `connector_reads`.

## Preflight (`make preflight`, section `agent_tools`)
- `browser_sidecar`: no binding → PASS "not enabled"; else both pins, then
  the worker (`connectors.browser_preflight` task — only the worker shares
  the `browser` network) asks `/healthz` with the token; an empty allowlist
  is WARN.
- `browser_egress`: the worker registers a probe-only call whose
  allowlist holds exactly `egress-probe.friday.internal` — a network alias
  of `egress-proxy` on the `browser` network, i.e. an allowlisted DNS name
  that resolves to a **private** address. The proxy must refuse
  `CONNECT egress-probe.friday.internal:443` with reason `private_address`
  (only the resolved-address filter can refuse it) and
  `CONNECT example.com:443` with reason `host_not_allowed`. A 403 for any
  other reason (`refused_dns_failed`, …) or any other status FAILs.

## Owner steps
1. Pin both base images in `deploy/docker/.env` (`BROWSER_PLAYWRIGHT_IMAGE`,
   `EGRESS_PROXY_PYTHON_IMAGE`), `make secrets`.
2. `docker compose --profile browser up -d --build browser egress-proxy`
   (not together with the voice, `signal`, `search` or `sandbox` profiles
   on the 8 GB Mac), restart the worker.
3. `/connectors`: switch on **Tarayıcı**, add the hosts it may open.
4. `make preflight` — `browser_sidecar` and `browser_egress` PASS.

# Runbook — connector catalogue, flow reads and the credential vault (Phase 15)

What Phase 15 added (`docs/prompts/phase-15-connectors/brief.md`): reads
approved flows may run unattended, an encrypted credential vault, a
declarative HTTP bridge with an SSRF guard and gated writes, four keyless
connectors (weather, Hacker News, Wikipedia, the owner's RSS/Atom feeds),
ntfy push notifications, and two keyed ones (Todoist, Notion). Nothing
listens anywhere new: the backend makes outbound HTTPS calls to the listed
public hosts only. Governance: `docs/security/mcp-governance.md`, ADR-010
amendments (D3 HTTP bridges, D4 feeds, branch 5 writes, branch 6b keyed
catalogue), each connector's twin in
`docs/mcp/`.

> **Phase 19 (ADR-023):** `make preflight` / `manage.py preflight` now
> calls only local and fake provider rows; every cloud provider row prints
> `WARN  provider:<name>  owner step: cloud call skipped` (never a go/no-go
> failure). A step below that needs a cloud row's PASS runs
> `make preflight-owner` (owner only, on a terminal: `FRIDAY_OWNER_PROBE=1`
> plus a typed `yes`).

## What runs where

| Piece | Where | What it may do |
|---|---|---|
| `/connectors` | the owner's browser (web, owner only) | switch connectors on/off, see which reads flows may use ("akışlar kullanabilir"), list feeds by name, store/rotate/trash credentials |
| `weather_forecast`, `weather_place_search` | read (personal) | Open-Meteo forecast for rounded coordinates; place search |
| `hn_front_page`, `hn_search` | read (firm data class, public source) | HN Search by Algolia |
| `wikipedia_summary` | read (firm data class, public source) | `tr/en/de/fr/es.wikipedia.org` page summary |
| `feed_items` | read (personal) | one of the owner's feeds, by name |
| `ntfy_publish` | gated write (personal) | one push notification to an ntfy.sh topic, after the owner approves the card |
| `todoist_tasks`, `todoist_projects` / `todoist_add_task` | reads / gated write (personal, vault token) | the owner's Todoist tasks and projects; add one task after approval |
| `notion_page`, `notion_page_text` / `notion_create_page` | reads / gated write (personal, vault secret) | pages shared with the owner's Notion integration; create a child page after approval |
| `github_issues`, `github_pull_requests` (Phase 21) | reads (firm; `personal` for a `sensitive` repo), **pollable** | the newest issues / pull requests of a registered repository, reduced by Friday to number, title, state, author, labels, timestamps, comments (PRs: draft, base, head) — never a body or URL; poll trigger `{"kind": "poll", "tool": "github_issues", "args": {"owner": "…", "repo": "…", "perPage": 20}, "every_minutes": 5}` (`docs/mcp/github.md`) |
| flow reads | approved flow versions | the reads above plus GitHub reads, `calendar_agenda`, `mail_search`, `ha_states` — unattended, every argument written literally in the flow |
| poll sources | approved poll triggers | `feed_items`, `hn_front_page`, `hn_search`, `todoist_tasks`, `mail_search` (Phase 20) and `github_issues`, `github_pull_requests` (Phase 21) |
| `connectors.tasks.purge_expired_trashed_credentials_task`, `..._feeds_task` | worker beat, daily | delete credentials/feeds trashed `TRASH_RETENTION_DAYS` ago |

All catalogue connectors bind to the **personal** workspace only (v1).

## 1. Switch a catalogue connector on (owner step)

`/connectors` → the connector's card → **Aç** (confirmation dialog). The
pins are checked at once (no network for HTTP connectors). Ask in chat,
e.g. "İstanbul'da hava nasıl?" (place search, then forecast), "Hacker
News'te bugün ne var?", "Wikipedia'da Ankara Kalesi". The chat shows the
source badge; the audit row is `connector.read`.

Wikipedia asks API clients for a contact in the User-Agent: optionally
set `FRIDAY_HTTP_USER_AGENT` in `.env`, e.g. `FridayOS/1.0 (contact: an
address you choose)`. Friday never puts your name or email there itself.

## 2. Feeds (owner step)

`/connectors` → switch **Beslemeler** on → the **Beslemeler** panel (below the cards) → a name
(`haberler`) and an https URL. Only you can add a URL: chat and flows can
only name one. A URL must be ASCII https on port 443 with a public host;
it is checked again on every fetch (a host that later resolves private
fails closed). Up to three https redirects are followed, each new host
re-checked. **Sil** moves a feed to the trash (restore on `/trash`).

## 3. Flows that read connectors

Write the read with literal arguments, approve the version (the review
lists the read under "Okuma aracı"), and the schedule or webhook runs it
unattended:

```json
{"schema": 1, "trigger": {"kind": "schedule", "at": "08:00"},
 "steps": [
  {"id": "hn", "kind": "read", "tool": "hn_front_page", "args": {"limit": 5}},
  {"id": "say", "kind": "notify", "text": "HN: {{ steps.hn.data.stories.0.title }}"}
 ]}
```

`steps.<id>.data` is the reduced result (when it fits the step cap,
`FLOWS_STEP_OUTPUT_MAX_BYTES`; the text copy is dropped first);
`steps.<id>.text` is the same as text. A templated argument
(`{{ input.x }}` or `{{ steps.… }}`; only `{{ now }}` is allowed) blocks approval (`unpinned_scope`) for connector reads.

## 4. Credentials (owner step; used by Todoist and Notion)

Set `FRIDAY_CREDENTIAL_KEY` first (see `docs/runbooks/flows.md` §2).
`/connectors` → **Kimlik bilgileri**: connector, name, kind (API key,
bearer, `user:password`) and the value (shown never again; a 4-character
hint only for values of 16+ characters). **Yenile** replaces the value;
**Sil** trashes it (unusable at once; restore on `/trash`).

Key rotation: put the old key in `FRIDAY_CREDENTIAL_KEY_PREVIOUS`, the
new one in `FRIDAY_CREDENTIAL_KEY`, restart web and worker, then

```bash
docker compose -f deploy/docker/compose.yml exec web uv run python manage.py rotate_credential_key
```

It re-encrypts every credential and flow webhook secret and fails (listing
id prefixes only) if any value is unreadable with both keys. Then remove
the previous key.

## 4a. ntfy, Todoist and Notion (owner steps)

Every write below is a card on `/approvals`: nothing is sent before you
approve it over the web. Chat ("Todoist'e yarın 9'da süt al ekle") and a
flow's `approval` step can only propose the card.

- **ntfy:** install the ntfy app, subscribe to a long random topic
  (on ntfy.sh a topic name works like a password), switch **ntfy** on.
  Ask "telefonuma bildirim at: …" and give the topic.
- **Todoist:** Todoist → Settings → Integrations → Developer → copy the
  API token. `/connectors` → **Kimlik bilgileri**: connector `todoist`,
  name `api_token`, kind bearer, the token. Switch **Todoist** on. Ask
  "Todoist'te bugün ne var?" (filter `today | overdue`; any Todoist
  filter works, e.g. `tomorrow`, `#İş`, `p1`).
- **Notion:** Notion → Settings → Connections → *Develop or manage
  integrations* → a new **internal** integration (give it only the
  capabilities you want: read content; insert content for page creation)
  → copy its secret. In Notion, open each page Friday may see → ••• →
  *Connections* → add the integration (Notion confines the secret to those
  pages and their children). `/connectors` → **Kimlik bilgileri**:
  connector `notion`, name `api_token`, the secret. Switch **Notion** on.
  Reads and writes take a page id (the 32 hex characters at the end of
  the page's URL). **In a flow's `approval` step, write the parent id as
  a lowercase dashed UUID** (`1a2b3c4d-5e6f-4071-8293-a4b5c6d7e8f9`): card
  arguments pass the flow scrubber, which treats 32 bare hex characters
  as a possible secret and redacts them, so the card is refused
  (`card_refused`). Either form works in reads and in chat.

A missing credential fails `not_configured`. Rotating a token: **Yenile**
on the credential row.

## 5. Limits and settings

`CONNECTOR_HTTP_PER_MINUTE` (30 per connector, shared across workspaces;
over it, or an upstream 429, the read fails `rate_limited`),
`FRIDAY_HTTP_USER_AGENT`, `CONNECTOR_READ_TIMEOUT_SECONDS`, per-operation
byte caps and cache TTLs (in each twin), `TRASH_RETENTION_DAYS`.

## 6. Health — `manage.py preflight`

| Row | Fail / warn means | Fix |
|---|---|---|
| `connectors_credentials` | credentials stored but no usable key, or a value (trashed ones too) unreadable with the configured keys | set the key; run the rotation with the old key as previous |
| `connectors_keyed` (WARN) | a keyed connector (Todoist, Notion) is switched on but its `api_token` credential is missing or trashed | store it on `/connectors` → **Kimlik bilgileri** |
| `connectors_http` | an HTTP connector's host does not resolve to public addresses, or a pin differs from its declared shape | check DNS / the network; a pin change is a reviewed manifest commit |

## 7. Read error codes

`not_allowed` (the SSRF guard or a redirect refused), `target_missing`
(404, or an unknown/trashed feed name), `rate_limited`, `timeout`,
`transport_error`, `protocol_error` (wrong content type, compressed body,
over the byte cap, bad JSON/XML), `pin_mismatch`, `not_configured`
(a missing credential).

## 8. Known limits

- HTTP connectors are bound to the personal workspace (D6); keyed ones
  use static tokens only (no OAuth2 helper yet, D6).
- Notion: first-level blocks only, the first 100; no database queries
  (data-source queries are `POST` reads, not supported by the bridge);
  page creation writes plain paragraphs only.
- Todoist: the first 50 matching tasks; no completion or edit tools.
- Wikipedia titles containing `/` are refused; IDN feed hosts must be
  written in punycode.
- App-event (polling) triggers for flows are not built yet (D6).

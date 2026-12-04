# `wikipedia` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/wikipedia.py`, version `1`
- **Kind:** `native` — a declarative HTTP bridge (ADR-010 amendment 2026-12-04)
- **Status:** active
- **Data class:** `firm` (public data); bound to personal workspaces only in v1
- **Workspace types:** personal
- **Read channels:** web, plus `flow`

## Source and maintenance
- Wikimedia REST API (`<lang>.wikipedia.org/api/rest_v1`), no key.

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate | work_log |
|---|---|---|---|---|---|---|
| `wikipedia_summary` | `summary` | read | `9e1bcea34d80768ec41b2582d0468c8613d3de4709cdd148bb962eea79704e06` | serializer (title 1-200 chars, no `/`, language enum) | — | — |

## Credentials
- None.

## Sandbox and network
- Outbound HTTPS to `tr|en|de|fr|es.wikipedia.org` only, through the SSRF
  guard; at most two same-host https redirects (canonical titles).

## Declarative HTTP bridge
- Host template `{lang}.wikipedia.org` (lang ∈ tr, en, de, fr, es),
  `GET /api/rest_v1/page/summary/{title}` (one encoded segment). Kept:
  title, description, extract, desktop page URL, type. 128 KB cap, cache
  1 h.
- Wikimedia User-Agent policy: `FRIDAY_HTTP_USER_AGENT` (the owner may add
  a contact; Friday never puts the owner's name or email there);
  `CONNECTOR_HTTP_PER_MINUTE`.
- Licence: text CC BY-SA 4.0 — every result carries "Wikipedia (CC BY-SA
  4.0)" and the page URL.

## Outbound data
- The article title (chosen by the owner, the chat router from the
  conversation, or an approved flow literally); no identity or workspace
  data. Titles containing `/` (e.g. "AC/DC") are refused in v1.

## Owner step
- Wikimedia's User-Agent policy asks for a contact: set
  `FRIDAY_HTTP_USER_AGENT` in `.env` to e.g. `FridayOS/1.0 (contact: <an
  address you choose>)`; Friday never fills it with your name or email.

## Prompt-injection surface
- Results are third-party text (titles, summaries, place names): projected
  to the declared fields, scrubbed, size-capped and fenced as connector
  data by the read pipeline; never instructions.

## Logging
- `connector.read` audit rows (connector, tool, channel -- `flow` for an
  approved flow's unattended read --, outcome, size; never arguments or
  results). No writes exist.

## Review
- Phase 15 branch 4, 2026-12-04: independent Sonnet review before merge.
  Re-review on any pin or host change.

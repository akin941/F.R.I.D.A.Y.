# `hacker_news` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/hacker_news.py`, version `1`
- **Kind:** `native` — a declarative HTTP bridge (ADR-010 amendment 2026-12-04)
- **Status:** active
- **Data class:** `firm` (public data); bound to personal workspaces only in v1 (Phase 15 D6)
- **Workspace types:** personal
- **Read channels:** web, plus `flow` for both reads

## Source and maintenance
- HN Search API by Algolia (`hn.algolia.com`), the search API linked from
  Hacker News; no key.

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate | work_log | Poll (Phase 20 D5) |
|---|---|---|---|---|---|---|---|
| `hn_front_page` | `front_page` | read | `cfd5817479c30396db8092cbec1429bba98fa8bfbac1f3648f33d0a4c6bc4134` | serializer (limit 1-30) | — | — | `stories[].id`, ≤ 30 |
| `hn_search` | `search` | read | `939921bf610fba7841356094d5a47a570d4c36ecedac7cb6ec1b2ca9e107ae33` | serializer (2-120 chars, limit 1-30) | — | — | `stories[].id`, ≤ 30 |

## Credentials
- None.

## Sandbox and network
- Outbound HTTPS to `hn.algolia.com` only, through the SSRF guard.

## Declarative HTTP bridge
- Host `hn.algolia.com`, `GET /api/v1/search` with `tags=front_page` or
  `tags=story&query=...`, `hitsPerPage`. Kept per story: title, url,
  points, comments, author, created_at, id (≤ 30). 256 KB cap, cache 5 min.
- User-Agent `FRIDAY_HTTP_USER_AGENT`; `CONNECTOR_HTTP_PER_MINUTE`.
- Terms: Algolia's public HN API; content belongs to its authors.

## Outbound data
- The search words (from the owner, the chat router choosing them from the
  conversation, or an approved flow literally); no identity or workspace
  data.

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

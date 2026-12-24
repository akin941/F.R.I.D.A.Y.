# `notion` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/notion.py`, version `1`
- **Kind:** `native` — a declarative HTTP bridge (ADR-010 amendments D3, branch 5) with two named reducers
- **Status:** active
- **Data class:** `personal`
- **Workspace types:** personal
- **Read channels:** web (+ approved flows through `flow_read`)

## Source and maintenance
- Notion REST API, `https://api.notion.com/v1`, header
  `Notion-Version: 2026-03-11` (a literal, part of each operation's pin;
  moving to a newer version is a reviewed manifest change). Verified
  against `developers.notion.com/reference` on 2026-12-04.

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate / user-invocable | work_log |
|---|---|---|---|---|---|---|
| `notion_page` | `page` (`GET /v1/pages/{page_id}`, reducer `notion_page_v1`) | read, flow read | `55e351ee290160918849e5676c8caf9c09c3a8915bdb0a77a6613f8bf88583ed` | serializer (page id: 32 hex, dashes optional, normalised) | — | — |
| `notion_page_text` | `page_text` (`GET /v1/blocks/{page_id}/children`, reducer `notion_blocks_v1`) | read, flow read | `30d80402a4ba6347e68a2f73b46211e4f629f19b30e3d33ec2d5ffc16fe608f1` | serializer (page id; limit 1-100) | — | — |
| `notion_create_page` | `create_page` (`POST /v1/pages`) | write | `53f70b430807d9ee17c4fcbd1975307ae5ab13cbe95d3bcef6ac2d1f66342ce4` | serializer (parent page id, title ≤ 200, text ≤ 20 000 chars / 50 paragraphs; builds the exact request body) | `notion_create_page` / yes, `draft_arguments` | no |

## Credentials
- An *internal integration* secret (Notion → Settings → Connections →
  Develop or manage integrations) in the credential vault as connector
  `notion`, name `api_token`; sent as `Authorization: Bearer`. The owner
  shares only the pages Friday may see with the integration — Notion
  itself confines the token to them. Missing → `not_configured`.

## Sandbox and network
- Outbound HTTPS to `api.notion.com` only, through the SSRF guard; no
  redirects; the POST is sent at most once, never retried (Notion may
  save a page and still answer 5xx: that is an `unknown_outcome`, never
  a retry).

## Declarative HTTP bridge
- Reducers flatten Notion's rich-text arrays: a page becomes `{id, url,
  title, created_time, last_edited_time, in_trash}` (title from the
  property of type `title`); block children become `{blocks: [{type,
  text, checked, has_children}], has_more}` for paragraph, heading 1-3,
  bulleted/numbered list item, to-do, toggle, quote, callout, code and
  child-page titles (other types keep only their type). Only first-level
  blocks; no pagination cursor in v1. Byte caps 256 KB / 1 MB. No cache.
- User-Agent `FRIDAY_HTTP_USER_AGENT`; `CONNECTOR_HTTP_PER_MINUTE`.
- Terms: Notion API terms and the integration's own capabilities (the
  owner may give it read-only content capabilities if they never want
  page creation).

## Drafting and flows
- Reads are flow reads (literal page ids). In a flow's `approval` step
  the parent id must be a lowercase dashed UUID: card arguments pass the flow
  scrubber, which redacts 32 bare hex characters as a possible secret
  (the card is refused: fail closed). The write is drafted by the
  chat router or a flow's `approval` step (`draft_arguments`,
  personal-data providers only); nothing is sent before the owner
  approves the card over the web. The approved arguments include the
  exact Notion body (`parent`, `properties`, `children`).

## Outbound data
- Page ids; for the write exactly the approved card's body.

## Prompt-injection surface
- Page text is owner- or collaborator-editable: it passes the read
  pipeline's scrub and fence as untrusted data.

## Logging
- `connector.read` audit rows (HMAC argument digest, no content);
  `connector.write.*` rows and the approval request; no work_log row.

## Review
- Phase 15 branch 6b, 2026-12-04: independent Sonnet review before merge.

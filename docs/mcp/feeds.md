# `feeds` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/feeds.py`, version `1`
- **Kind:** `native` — `connectors/bridges/feeds.py` over the declarative HTTP executor (ADR-010 amendment 2026-12-04)
- **Status:** active
- **Data class:** `personal` (the feed list reflects the owner's interests)
- **Workspace types:** personal
- **Read channels:** web, plus `flow` (`flow_read`, Phase 15 D1)

## Source and maintenance
- Any RSS 2.0 or Atom feed the owner lists by name on `/connectors`
  (`connectors.Feed`); parsed with `defusedxml==0.7.1` (hash-locked in
  `backend/uv.lock`).

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate | work_log | Poll (Phase 20 D5) |
|---|---|---|---|---|---|---|---|
| `feed_items` | `items` | read | `a7438a99ba9381afa8679bcd3b4b3166bf2c94bf1527c6da6442eaf3a63e3f21` | the feed **name** must be one of the owner's live feeds (else `target_missing`); limit 1-20 | — | — | `items[].link`, ≤ 20 |

## Credentials
- None; a feed never carries a credential (cross-host redirects are
  refused for anything with one).

## Sandbox and network
- The owner's feed URLs only: https, port 443, a DNS name (no IP literal,
  no userinfo, no fragment), resolving to public addresses — checked when
  the owner saves it and by the SSRF guard on every fetch (a URL that later
  resolves private fails closed, audited as the read's outcome).
- Up to three https redirects, which may change host; each new host is
  checked and resolved again.

## Declarative HTTP bridge
- Host: from the owner's feed URL. `GET` the URL as saved.
- Accepted types: `application/rss+xml`, `application/atom+xml`,
  `application/xml`, `text/xml`, `application/rdf+xml`; 1 MB cap; no cache.
- Kept per item: title (300 chars), link (http/https only), published,
  summary (HTML stripped, 500 chars); at most 20 items. `defusedxml` with
  DTDs, entities and external references forbidden.
- User-Agent `FRIDAY_HTTP_USER_AGENT`; `CONNECTOR_HTTP_PER_MINUTE`.
- Terms: each feed's own; Friday shows items to the owner only.

## Outbound data
- A GET of the saved URL; no identity, workspace or conversation data.

## Prompt-injection surface
- Feed titles and summaries are third-party text: reduced, scrubbed,
  size-capped and fenced as connector data; never instructions.

## Logging
- `connector.read` (outcome, size; never the URL or items);
  `connector.feed_added` / `_trashed` / `_restored` / `_purged` with
  the feed name and host only.

## Review
- Phase 15 branch 4b, 2026-12-04: independent Sonnet review before merge.

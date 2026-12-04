# `ntfy` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/ntfy.py`, version `1`
- **Kind:** `native` — a declarative HTTP bridge with one gated write (ADR-010 amendments D3, branch 5)
- **Status:** active
- **Data class:** `personal`
- **Workspace types:** personal
- **Read channels:** none used (no read tool)

## Source and maintenance
- ntfy (open-source pub-sub notification service), public server
  `ntfy.sh`; no account or key for public topics.

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate / user-invocable | work_log |
|---|---|---|---|---|---|---|
| `ntfy_publish` | `publish` | write | `1454aa5380489440473f78e1bb590bc62ab82ac7f8716fb83e637def332c0c9d` | serializer (topic 8-64 chars `[A-Za-z0-9_-]`, message ≤ 4000 characters and 4000 UTF-8 bytes, title ≤ 200, priority 1-5) | `ntfy_publish` / yes, `draft_arguments` | no |

## Credentials
- None. On the public server a topic name works like a password: choose a
  long random topic and subscribe to it in the ntfy app. The topic is in
  the approval payload and the card (the owner's own database), never in
  an audit row or log.

## Sandbox and network
- Outbound HTTPS to `ntfy.sh` only, through the SSRF guard; the POST is
  sent at most once, never redirected or retried.

## Declarative HTTP bridge
- Host `ntfy.sh`, `POST /` with a JSON body `{topic, message, title,
  priority}`; kept from the response: `id`, `time` (16 KB cap). No cache.
- User-Agent `FRIDAY_HTTP_USER_AGENT`; `CONNECTOR_HTTP_PER_MINUTE`.
- Terms: ntfy.sh's public service terms (rate limits per visitor).

## Drafting and flows
- The chat router and a flow's `approval` step may draft the card
  (`draft_arguments`); the topic can then come from the owner's words, so
  drafting runs on personal-data providers only. Nothing is sent before
  the owner approves the card over the web.
- In an approvable flow every argument (topic, title, message, priority)
  must be written literally (connector writes declare no destination
  fields: fail closed) — dynamic message text from earlier steps is not
  possible unattended in v1.

## Outbound data
- Exactly the approved card's topic, title, message and priority.

## Prompt-injection surface
- None inbound (no read); the response is reduced to id and time.

## Logging
- `connector.write.*` audit rows and the approval request; no work_log
  row (a notification is not memory-worthy).

## Review
- Phase 15 branch 6, 2026-12-04: independent Sonnet review before merge.

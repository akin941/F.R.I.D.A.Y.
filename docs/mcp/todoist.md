# `todoist` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/todoist.py`, version `1`
- **Kind:** `native` — a declarative HTTP bridge (ADR-010 amendments D3, branch 5)
- **Status:** active
- **Data class:** `personal`
- **Workspace types:** personal
- **Read channels:** web (+ approved flows through `flow_read`)

## Source and maintenance
- Todoist unified API v1, `https://api.todoist.com/api/v1` (REST v2 and
  Sync v9 were shut down in 2025). Verified against
  `developer.todoist.com/api/v1` on 2026-12-04.

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate / user-invocable | work_log | Poll (Phase 20 D5) |
|---|---|---|---|---|---|---|---|
| `todoist_tasks` | `tasks` (`GET /api/v1/tasks/filter`) | read, flow read | `7d940921556147cfedfb7893927b33493fda7b18f1c9203596ef840a332b10d1` | serializer (filter query ≤ 300 chars, default `today \| overdue`; limit 1-50) | — | — | `tasks[].id`, ≤ 50 |
| `todoist_projects` | `projects` (`GET /api/v1/projects`) | read, flow read | `2648829731bf1772d3bd9ed54d98cd4a82a6f262426d7afb65d55fe70dae5eb0` | no arguments | — | — | — |
| `todoist_add_task` | `add_task` (`POST /api/v1/tasks`) | write | `bcd19e2a7ae9f116b9c66dbd932a71ce766e6249e1f6d3f6e0f43b9c15ab26fd` | serializer (content ≤ 500, description ≤ 4000, project id `[A-Za-z0-9]{1,40}`, due string ≤ 100 + language enum, priority 1-4) | `todoist_add_task` / yes, `draft_arguments` | no | — |

## Credentials
- The owner's personal API token (Todoist → Settings → Integrations →
  Developer) in the credential vault as connector `todoist`, name
  `api_token` (kind `bearer` or `api_key`); sent as
  `Authorization: Bearer`. It grants full access to the owner's Todoist
  account — Friday only ever calls the three declared operations.
  Missing → `not_configured`.

## Sandbox and network
- Outbound HTTPS to `api.todoist.com` only, through the SSRF guard;
  no redirects followed; the POST is sent at most once, never retried.

## Declarative HTTP bridge
- Kept from responses: per task `id, content, description, project_id,
  priority, due.date, due.string, due.is_recurring, labels`; per project
  `id, name, inbox_project, is_archived, parent_id`; from a created task
  `id, content, project_id, due.date`. Byte caps 512 KB / 64 KB. No cache
  (credentialed).
- User-Agent `FRIDAY_HTTP_USER_AGENT`; `CONNECTOR_HTTP_PER_MINUTE`.
- Terms: Todoist API terms; the token is the owner's own, used only for
  the owner's own account.

## Drafting and flows
- Reads are flow reads: an approved flow may read tasks with a literal
  filter. The write is drafted by the chat router or a flow's `approval`
  step (`draft_arguments`, personal-data providers only); nothing is sent
  before the owner approves the card over the web.

## Outbound data
- The filter query; for the write exactly the approved card's fields.

## Prompt-injection surface
- Task content and descriptions are third-party-editable text (shared
  projects): they pass the read pipeline's scrub and fence as untrusted
  data; a write still needs the owner's approval.

## Logging
- `connector.read` audit rows (HMAC argument digest, no content);
  `connector.write.*` rows and the approval request; no work_log row.

## Review
- Phase 15 branch 6b, 2026-12-04: independent Sonnet review before merge.

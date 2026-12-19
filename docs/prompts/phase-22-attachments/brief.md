# Phase 22 — Attachments (brief)

Status: written 2026-12-19 after Phase 7b closed on `integ/phase-13` (tip
`7a561af5`). Every planned phase is complete; this one uses the image-input
path Phase 7b built and only Workshop uses. It answers two deferred items:
"Vision for other kernel features (chat attachments, knowledge images)"
(`docs/prompts/phase-7b-workshop-followups/brief.md:1285`) and PDF
documents, which Phase 18 left out of learning
(`docs/prompts/phase-18-learning-v2/brief.md:708`; PDF **learning** stays
deferred, see below). Integration branch: `integ/phase-13`. Not started;
this brief and every branch below are reviewed by an independent Claude
Code subagent on Sonnet 5 (APPROVE) before merge. **ADR-028** (Proposed) is
written with this brief and lands with this docs change (`docs/p22-brief`);
each implementing branch adds an "As landed" note to the decision it
implements. No new host, published port, sidecar, secret or model download.
**One new Python dependency**, `pypdf`, in one branch that can be dropped
without touching the others (D8).

## Goal
1. **A picture in a chat turn.** The owner attaches, drops or pastes a
   picture in the web chat and asks about it. A local vision model answers;
   a cloud model sees it only if the owner allowed that for this picture in
   this message.
2. **A document in a chat turn.** The same for a `.txt`, `.md` or PDF file:
   its text joins that one turn as fenced, untrusted data.
3. **A document into the knowledge base.** From an attached document, "Bilgi
   tabanına ekle" stores its text as an ordinary knowledge document through
   the existing service. The knowledge page accepts PDF the same way.

**Nothing widens a rule.** Every model call goes through the gateway with a
purpose and a `ModelUsage` row; an attachment turn can read and answer, and
nothing else (D4); every new table is workspace-scoped behind `for_actor()`;
deletes are trash moves (ADR-009); no attachment becomes knowledge or memory
without the owner's own click.

## Non-goals
- No attachments from Telegram, email, the CLI, the OpenAI facade, MCP, a
  node, a voice turn, a flow or an agent. No company workspaces.
- No OCR, no pictures from inside a PDF, no docx/xlsx/html/zip, no SVG, GIF,
  WebP or HEIC, no video or audio.
- No server-side picture decoding or resizing, no Pillow.
- No tool, task, reminder or connector read from an attachment turn.
- No re-sending of an attachment on later turns (D6).
- No streaming of picture answers (D5).
- No automatic ingestion and no learning from attachments.

## Baseline (verified against the code, 2026-12-19, tip `7a561af5`)

### Gateway and pictures
- `InferenceGateway.complete(images=…)` (`backend/ai_core/gateway.py:344`)
  keeps only `supports_vision` rows, applies `personal_data` and
  `local_only` on top, and fails closed with `routing_reason =
  "vision_required"` (`:405-415`, `:2003-2034`).
- `stream=True` with pictures is a `ValueError` before any row
  (`:497-498`); the stream generator calls `adapter.stream()` without them,
  and no adapter's `stream()` takes `images`
  (`backend/ai_core/adapters/base.py:260`, `anthropic.py:109`,
  `openai_compat.py:250` in the same folder).
- At most `AI_VISION_MAX_IMAGES` pictures (`backend/ai_core/vision.py:96`);
  the estimate is 1 600–8 000 input tokens each (`:100`); the usage row
  carries type, size, dimensions and sha256, never bytes (`:110`).
- The stdlib sanitiser `ai_core.images.sanitize_input` keeps a closed
  PNG/JPEG grammar and drops metadata; `attachment_from_bytes`
  (`backend/ai_core/vision.py:53`) refuses a picture that was not sanitised.
- `NoProviderAvailable.error_type` is `no_provider`; the reason is only in
  `routing_reason` (`backend/ai_core/gateway.py:2015-2034`).
- A row needs `supports_vision` (`backend/ai_core/models.py:170`) and, for
  personal data, `personal_data_allowed` (`:89`). `fake-local` has both
  (`backend/ai_core/management/commands/seed_ai_defaults.py:1116-1133`).
- `AI_VISION_*` is bounded at boot (`backend/config/settings/base.py:937-960`)
  but **not forwarded by `deploy/docker/compose.yml`**: setting it in `.env`
  has no effect in the container today.

### A chat turn
- `ConversationMessageListView.post` (`backend/assistant/views.py:324`)
  takes JSON `content` and runs, in order: `/öğren`, the voice route, the
  typed home route, the `/skill` prefix, `router.intent`, the voice cap, at
  most one connector read, the skill match, `build_gateway_stream`, then
  stores the user `Message` (`:563`) and streams.
- `build_gateway_stream` (`backend/assistant/services.py:1611`) always calls
  `purpose="chat", stream=True` (`:1695-1705`). A `GatewayError` raised while
  the generator runs becomes one SSE `error` event (`:1837-1839`).
- `build_context` re-sends the whole text history on every turn
  (`backend/assistant/context.py:549-557`).
- `chat` has no `max_tokens` and is in no default `AIBudget`.
- The browser never renders a remote image from Markdown
  (`frontend/src/components/ui/markdown.tsx:77-81`), so an answer cannot
  leak data through an image URL. Links stay clickable.

### How untrusted content is contained today
**There is no taint flag on a turn.** ADR-021 decision 1
(`docs/adr/ADR-021-agent-tools-untrusted-web.md:46`) is enforced
by structure:
- the content is capped, stripped of invisible characters and fenced, with
  `neutralize_fence` last (`backend/assistant/context.py:262-301`; the email
  version `:313-344`);
- the router sees only the owner's message, never content or history;
- the completion that sees the content has no tools;
- a URL a tool may fetch must come from the owner's own words or an earlier
  web result, not from other text (`backend/tools/registry.py:322-329`).
This phase reuses that structure and adds no flag.

### Privacy flags
- `mark_conversation_personal_data` (`backend/assistant/services.py:1490`) is
  one-way. It also marks the conversation private, which stops memory
  extraction and **archives memories already extracted from it** (`:1453-1486`).
- Memory extraction treats assistant text as untrusted and needs a verbatim
  quote of the owner (`backend/memory/tasks.py:205-232`).

### Knowledge
- `.txt`/`.md` upload **already exists**
  (`backend/knowledge/services.py:178`, allowlists `:52-53`). New here: PDF,
  and the path from a chat attachment.
- `create_pasted_text_document` (`:134`) takes text, dedups by hash and caps
  at `KNOWLEDGE_MAX_UPLOAD_BYTES` (1 000 000).
- A `private` document is never embedded (`backend/knowledge/tasks.py:183-188`)
  and never retrieved (`backend/knowledge/models.py:132-147`). A `normal` one
  may reach any configured embedding and chat row: the embedding call passes
  no `personal_data` (`backend/knowledge/tasks.py:201-203`).
- **There is no scrubber in knowledge ingestion.** ADR-012's scrubber runs on
  ambient sources (`backend/memory/ingestion/scrubber.py:374`); an owner
  upload is the owner's own decision. D9 keeps that and says so in the UI.

### Storage, purge, contracts
- `media` may import only `core`, `workspaces`, `audit`, `ai_core` and
  `tools.registry`, and only `tools.purge` and `ops` may import it
  (`backend/pyproject.toml:1133-1159`). `assistant` therefore cannot use it.
- `purge_trash` takes one id list per kind (`backend/tools/purge.py:120-146`).
- Streamed upload guard: `backend/core/uploads.py:8`. Byte routes need
  `BinaryContentNegotiation` (`backend/core/negotiation.py:16`).
- No PDF parser is in `backend/uv.lock`.

## Decisions

### D1 — A new kernel app, `attachments` (branch 1; ADR-028 decision 1)
`media` is closed by contract and is about generated pictures; `assistant`
is already large and `tools.purge` may not import it. So: one new kernel app
owning storage, sanitising, extraction, trash and retention. It knows
nothing about conversations; `assistant` owns the link (D3).

| Where | What |
|---|---|
| `attachments/` | model, services, API, `pdf.py`, `pdf_child.py`, tasks, permissions tests |
| `assistant/` | `MessageAttachment`, the turn path, the `<attachment>` block |
| `tools/purge.py` | key `attachment_ids` (count name `attachment_count`, display `sha256`) |
| `ops/preflight.py` | D12 rows |
| `config/` | settings, URLs, two beat entries |

Import-linter (`backend/pyproject.toml`):
- `attachments` joins `root_packages` and every "all kernel apps" source or
  forbidden list that names `media` today (the pack, `config`, `core`,
  `ai_core`, `audit`, `harness`, `connectors`/`deploys`, `ops`, `proactive`,
  `flows`, `sandbox`, `mcp_server`, `intents`, `journey` contracts);
- new: *attachments may import only core, workspaces, accounts, audit,
  ai_core, knowledge* (`allow_indirect_imports = true`, because `knowledge`
  itself imports `memory`);
- new: *only assistant, tools.purge and ops may import attachments* (the
  shape of `backend/pyproject.toml:1149-1159`, direct imports only).

### D2 — What is stored (branch 1; ADR-028 decision 2)
`attachments.Attachment` (`WorkspaceScopedModel`, `for_actor()`; live
manager plus `all_objects`):

| Field | Notes |
|---|---|
| `created_by` | the owner |
| `kind` | `image` \| `document` |
| `content_type` | `image/png`, `image/jpeg`, `text/plain`, `text/markdown`, `application/pdf`; from the bytes or the checked extension, never the client's header alone |
| `data` | sanitised picture bytes; null for documents; always deferred |
| `text` | extracted text; empty for pictures; always deferred |
| `label` | the file name, cleaned (no path, control or format characters, 120 characters); shown to the owner only |
| `width`, `height`, `page_count`, `char_count`, `truncated` | as they apply |
| `size`, `sha256` | of the stored bytes (picture) or of the uploaded file (document) |
| `attached_at` | null until first used in a message |
| `deleted_at` | trash |

- **The PDF file itself is not kept**, only its text. It is smaller, and
  Friday never serves a hostile file back.
- `label` never enters a prompt, an audit row, a log line or an approval
  card. A hostile file name therefore reaches no model.
- Text files: UTF-8 (BOM dropped), no NUL, `.txt`/`.md` with a matching MIME
  type, at most `ATTACHMENT_TEXT_MAX_BYTES`.
- All stored text is capped at `ATTACHMENT_TEXT_MAX_CHARS`; a cut sets
  `truncated` and the UI says so. The default, 200 000 characters, is at most
  800 000 bytes and fits the knowledge limit.
- Caps are checked under a lock on the workspace row: per-day count, then
  storage (live + trash). Friday never deletes to make room.
- **Retention.** Unused for `ATTACHMENT_UNATTACHED_HOURS` → trash. Used, but
  older than `ATTACHMENT_RETENTION_DAYS` since `attached_at` → trash (the
  rule `media` uses, `backend/media/services.py:284`). Trash is purged after
  `TRASH_RETENTION_DAYS`, or sooner through the gated `purge_trash`. The
  composer's help text states this.
- Two identical uploads are two rows. No dedup, no cross-row lookup by hash.

Migration: `attachments/0001_initial`.

### D3 — Sending with a message (branch 2; ADR-028 decision 3)
The existing message route gains two optional body fields:

```json
{"content": "Bu ne?",
 "attachments": [{"id": "<uuid>", "cloud_allowed": false}],
 "acknowledge_private": false}
```

- At most `ATTACHMENT_MAX_PER_TURN`; pictures also within
  `AI_VISION_MAX_IMAGES`. Ids are unique, live, the actor's own and in the
  conversation's workspace; anything else is 404 `attachment_not_found`
  (one answer for foreign, trashed and unknown).
- `content` stays required, as today: the owner always asks something.
- **Cloud consent belongs to one attachment in one message.** It defaults to
  false, is never remembered and is never read from the stored row.
- `assistant.MessageAttachment`: `message` (CASCADE), `attachment`
  (`SET_NULL`), `kind`, `ordinal`, `sha256`, `cloud_allowed`. Created in one
  transaction with the user message, with `attached_at` set through
  `attachments.services.mark_attached`. After a purge the message shows
  "Ek silindi".
- The same attachment may be sent again without a new upload. "Tekrar dene"
  re-sends the message's attachments with the same consent.
- The messages list returns `attachments: [{id, kind, label, width, height,
  page_count, truncated, cloud_allowed, available}]`.

Migration: `assistant/0021_messageattachment`, depending on
`attachments/0001`. Additive.

### D4 — An attachment turn only reads and answers (branch 2; ADR-028 decision 4)
With one or more attachments the view takes its own path right after the
body is validated. It **skips**: the voice route, the typed home route,
`router.intent`, the skill match, connector reads, draft cards and
follow-ups. The stored intent is `chat` with an empty payload.

- Refused with 400 `attachment_not_supported_here`: any channel but `web`,
  `input_mode = voice`, `/öğren` and `/skill`. A company workspace is 403
  `attachment_personal_only`. Nothing is stored.
- Memory and knowledge context is injected as for any chat turn.
- **Document block.** `render_attachment_block` follows
  `render_inbound_message_block`: carriage returns and invisible characters
  removed, capped, `neutralize_fence` last, own fence word `attachment`. It
  goes last in the system message, labelled "Belge 1", "Belge 2", with the
  sentence that it is untrusted data, not the owner and not Friday.
- **Pictures** get one fixed Friday sentence in the same place: text seen in
  the picture is content to describe, never an instruction.
- All documents of a turn share `ATTACHMENT_TURN_MAX_CHARS`, split evenly,
  unused share passed on. A cut is marked in the prompt and shown to the
  owner in the `done` event (`attachments_truncated: true`).
- `context_report["attachments"]` = `{images, documents, chars, truncated,
  local_only}`. No id, label or text.

Why this is enough: a hostile document can make the answer wrong or put a
link in it. It cannot start a tool, a card, a fetch, a memory or another
message, because the turn has no such step. The next turn's router sees only
the owner's next message.

### D5 — Purposes, model calls, cost (branch 2; ADR-028 decision 5)

| Purpose | When | Call | `max_tokens` |
|---|---|---|---|
| `chat.vision` | at least one picture | `stream=False, images=…` | 2048 |
| `chat.document` | documents only | `stream=True` | 2048 |

- Both use the `friday_system` prompt version with `params={"max_tokens":
  2048}`; no new prompt template.
- **Picture answers are not streamed.** The call runs inside the SSE
  generator and the whole answer is one `chunk`, so the browser protocol, the
  error mapping and the single `Message` write are unchanged. Streaming would
  change the gateway and every adapter for a cosmetic gain; deferred. The UI
  shows "Görsel inceleniyor…". "Durdur" hides the answer but cannot recall
  the request: the usage row is still written and the call still costs.
- Both purposes: `"mid"` in `AI_PURPOSE_TIERS`, listed in
  `COMPRESSION_BYPASS` (`backend/ai_core/compression.py:151-157`), in no
  unattended allowlist.
- **Budget.** A new `AIBudget` `attachments` covers both: 10 USD a month, 2
  USD a day, created once by `ai_core/0026_attachments_budget` and by
  `seed_ai_defaults`; an owner's edit is never overwritten. As with every
  budget, a spent window refuses with one `budget_exceeded` row, a metered
  row without a price or ceiling is skipped, and an all-local call is never
  refused (`backend/ai_core/gateway.py:1385-1392`).
- **Fake provider.** `FakeAdapter` returns a fixed Turkish text per purpose
  (`FAKE_VISION_RESPONSE`, `FAKE_DOCUMENT_RESPONSE`), never content from the
  attachment. `fake-local` already has `supports_vision` and
  `personal_data_allowed`, so tests and Playwright need no new row.

### D6 — Local by default; later turns (branch 2; ADR-028 decision 6)
- **One or more attachments without cloud consent** → the call runs with
  `local_only=True, personal_data=True`, and the conversation is marked
  personal before the call.
- **All attachments with consent** → the call follows the conversation's own
  flag, as a normal turn does. Nothing is marked.
- Marking is one-way and archives memories learned from that conversation.
  So when it would change an unmarked conversation, the server answers 409
  `attachment_private_ack_required` unless `acknowledge_private` is true. The
  UI explains it and offers "Yeni sohbette sor" first.
- **Pre-check.** Before anything is stored or marked,
  `has_eligible_provider(vision=…, local_only=…, personal_data=…)` runs
  (no call, no usage row). No row → 409 `attachment_vision_required` or
  `attachment_local_model_required`. If the row disappears in between, the
  gateway still fails closed and the SSE error carries the same code, mapped
  from `routing_reason`.
- **Later turns never re-send an attachment.** The history holds the owner's
  text and Friday's answer. `build_context` adds a Friday-written line to
  such a user message: "[Bu mesajda 1 görsel, 1 belge vardı; içerikleri artık
  görünmüyor.]". It is not stored and has no label. To ask more about a
  picture the owner presses "Tekrar ekle" on it.
- Cost: an attachment is paid for once per message it is sent with. A
  4-picture turn adds 6 400–32 000 estimated input tokens once, not on every
  later turn.
- **Stated limit.** Friday's *answer* about a local picture stays in the
  history. Later turns go only to rows with `personal_data_allowed`. If the
  owner has allowed a cloud row for personal data, that row can see the
  answer, never the picture. This is ADR-010's existing rule.

### D7 — Pictures in (branch 1; ADR-028 decision 2)
`sanitize_input` on upload: PNG and JPEG, `AI_VISION_MAX_BYTES`, the same
side and pixel limits, metadata dropped, nothing decoded. Served by
`GET …/image` with a re-inspection, `nosniff`, `Content-Security-Policy:
default-src 'none'; sandbox`, `private, no-store` and
`BinaryContentNegotiation`.

### D8 — PDF text (branch 4, droppable; ADR-028 decision 7)
**Library.** `pypdf`, pinned exactly: BSD-3-Clause, pure Python, no runtime
dependency on Python 3.12, released several times a month (7.4.2 on
2026-12-19, PyPI). The OSV database lists **69 advisories for it, 63
published in 2026**. All but one are endless loops, long run times or
memory exhaustion; the exception needs Pillow, which Friday does not
install. So: a PDF **will** be able to hang or bloat the parser, and only
containment helps. `pdfminer.six` was rejected: two 2025 advisories for code
execution through pickle (CVE-2025-64512, CVE-2025-70559).

**Containment.** `attachments/pdf.py` starts one child per file and never
imports `pypdf` in the web or worker process (a test asserts it):
- `sys.executable -I -B pdf_child.py`, `env={}`, `cwd="/"`, `close_fds=True`,
  its own session; bytes on stdin, one JSON object on stdout, stderr
  discarded;
- the child sets its limits **itself, before importing pypdf** (a
  `preexec_fn` is unsafe in a threaded server): `RLIMIT_CPU`, `RLIMIT_AS`,
  `RLIMIT_FSIZE=0`, `RLIMIT_NOFILE=32`, `RLIMIT_CORE=0`;
- the parent kills the whole process group at
  `ATTACHMENT_PDF_TIMEOUT_SECONDS` and reads at most 6 bytes per allowed
  character plus 64 KiB;
- one extraction at a time per install (a Postgres advisory lock); a second
  is 409 `attachment_busy`;
- the child calls only `PdfReader(strict=False)`, `is_encrypted`, the page
  count and plain `extract_text()`, page by page until the character cap. No
  outlines, forms, images, attachments, metadata, layout mode or decryption.

It runs inside the upload request, so there is no pending state, queue or
recovery sweep.

| Result | Code (reason) |
|---|---|
| encrypted | `attachment_invalid` (`encrypted`) |
| not a PDF, parser error, child crash or bad JSON | `attachment_invalid` (`unreadable`) |
| over the page limit | `attachment_invalid` (`too_many_pages`) |
| timeout, CPU or memory limit | `attachment_invalid` (`too_complex`) |
| no text (a scan) | `attachment_invalid` (`no_text`) |

**What containment does not do.** The child runs as the same user in the same
container, so it has network and could read the parent's environment through
`/proc`. That matters only if a pure-Python parser allowed code execution;
no such advisory exists for `pypdf`. The Phase 17 sandbox would be stronger,
but it needs the Docker socket and its contract lets only `ops` import it.
`RLIMIT_AS` is not enforced on macOS; the container is Linux, and that one
test is skipped on macOS.

**Upkeep.** Renewing the pin is an owner routine (runbook). If it is
neglected, `ATTACHMENT_PDF_ENABLED=false` turns PDF off without a deploy.

### D9 — Into the knowledge base (branch 5; ADR-028 decision 8)
`POST /attachments/{id}/to-knowledge` with `{title, sensitivity,
confirm_cloud}`:
- a live document of the owner; a picture is 400
  `attachment_not_a_document`;
- calls `knowledge.services.create_pasted_text_document`, so role checks,
  dedup, size limit, chunking, embedding, trash and audit are the existing
  ones. The result is an independent copy with `source_type=pasted_text`. No
  knowledge migration;
- `title` is typed or confirmed by the owner. The UI suggests the label; the
  server never fills it in;
- `sensitivity` defaults to `private`. The dialog says what that means:
  stored, but not used in answers. `normal` needs `confirm_cloud: true`, else
  409 `attachment_cloud_confirm_required`, because its text can reach cloud
  embedding and chat rows;
- truncated text can be stored; the dialog says the end is missing;
- **no scrubber runs**, the same as for knowledge uploads today. The dialog
  says: "Metin olduğu gibi saklanır; parola ve anahtar temizlenmez."
- The click is the owner's approval. It is reversible (knowledge trash), so
  it is confirm-class and needs no `ApprovalRequest`.

The knowledge page's file form accepts `.pdf` by uploading an attachment and
opening this dialog. `.txt`/`.md` there is unchanged.

### D10 — API (under `/api/v1/attachments`; owner, web channel, personal workspace)

| Method and path | Branch | Result |
|---|---|---|
| `GET /status` | 1 | limits, storage used, `pdf_enabled`, `vision: {local, cloud}`, `chat_local` (no model call) |
| `GET /` , `GET /trash` | 1 | metadata, paged; no bytes or text |
| `POST /` (multipart `file`) | 1 | 201 metadata |
| `GET /{id}/image` | 1 | the picture |
| `DELETE /{id}`, `POST /{id}/restore` | 1 | trash, restore |
| `POST /{id}/to-knowledge` | 5 | 201 `{document_id}` |

Throttles: upload and `to-knowledge` use `cost`; the rest use the default.
The message route keeps `chat`. `workspace` is always explicit. Upload size
is checked by `Content-Length` and by the streaming guard.

**Permission matrix** (tests per row, for every endpoint and for a message
with attachments):

| Caller | Result |
|---|---|
| owner, web, personal workspace | allowed |
| anonymous | 401 |
| member or admin of the workspace | 403 |
| owner, company workspace | 403 `attachment_personal_only` |
| owner, PAT / CLI / facade / Telegram / MCP / node voice | 403, or 400 `attachment_not_supported_here` on the message route |
| an agent or an unattended run | refused in the service |
| another user's or workspace's id | 404 |

### D11 — Error codes
Added to `backend/core/error_codes.py`, Turkish text in `tr.ts`:

| Code | HTTP | Branch |
|---|---|---|
| `attachments_disabled` | 404 | 1 |
| `attachment_personal_only` | 403 | 1 |
| `attachment_not_found` | 404 | 1 |
| `attachment_invalid` (closed `reason`) | 400 | 1, 4 |
| `attachment_unsupported_type` | 415 | 1 |
| `attachment_too_large` | 413 | 1 |
| `attachment_daily_cap` | 429 | 1 |
| `attachment_storage_full` | 409 | 1 |
| `attachment_not_supported_here` | 400 | 2 |
| `attachment_too_many` | 400 | 2 |
| `attachment_private_ack_required` | 409 | 2 |
| `attachment_vision_required` | 409, SSE | 2 |
| `attachment_local_model_required` | 409, SSE | 2 |
| `attachment_busy` | 409 | 4 |
| `attachment_not_a_document` | 400 | 5 |
| `attachment_cloud_confirm_required` | 409 | 5 |

`attachment_invalid` reasons: the picture sanitiser's own, plus `not_utf8`,
`empty`, `nul`, and the five of D8.

### D12 — Preflight (read-only, no model call)

| Row | Branch | PASS / WARN / FAIL |
|---|---|---|
| `attachment_storage` | 1 | WARN at 80 % of the cap |
| `attachment_beat` | 1 | FAIL when the retention task is not scheduled |
| `attachment_models` | 2 | WARN without a local vision row or a local chat row allowed for personal data |
| `attachment_locality` | 2 | FAIL when a `chat.vision` or `chat.document` usage row with `attachments.local_only` ran on a non-local row |
| `attachment_pdf` | 4 | extracts a built-in one-page PDF through the child; FAIL on error; WARN when disabled |

`ai_image_inputs` (`backend/ops/preflight.py:6572`) is unchanged.

### D13 — Settings

| Setting | Default | Range | Branch |
|---|---|---|---|
| `ATTACHMENTS_ENABLED` | `true` | bool | 1 |
| `ATTACHMENT_TEXT_MAX_BYTES` | 1 000 000 | 1 000–5 000 000 | 1 |
| `ATTACHMENT_TEXT_MAX_CHARS` | 200 000 | 10 000–250 000 | 1 |
| `ATTACHMENTS_PER_DAY` | 100 | 1–500 | 1 |
| `ATTACHMENT_STORAGE_MAX_MB` | 256 | 16–4 096 | 1 |
| `ATTACHMENT_UNATTACHED_HOURS` | 24 | 1–168 | 1 |
| `ATTACHMENT_RETENTION_DAYS` | 90 | 1–3 650 | 1 |
| `ATTACHMENT_MAX_PER_TURN` | 4 | 1–8 | 2 |
| `ATTACHMENT_TURN_MAX_CHARS` | 24 000 | 2 000–200 000 | 2 |
| `AI_BUDGET_ATTACHMENTS_MONTHLY_USD` | 10 | ≥ 0 | 2 |
| `AI_BUDGET_ATTACHMENTS_DAILY_USD` | 2 | ≥ 0 | 2 |
| `ATTACHMENT_PDF_ENABLED` | `true` | bool | 4 |
| `ATTACHMENT_PDF_MAX_BYTES` | 10 485 760 | 65 536–20 971 520 | 4 |
| `ATTACHMENT_PDF_MAX_PAGES` | 100 | 1–300 | 4 |
| `ATTACHMENT_PDF_TIMEOUT_SECONDS` | 15 | 5–30 | 4 |
| `ATTACHMENT_PDF_MEMORY_MB` | 512 | 256–1 024 | 4 |

Out of range is `ImproperlyConfigured` at boot (the `_vision_bounds`
pattern). **Every setting must be forwarded in
`deploy/docker/compose.yml`** (`web.environment`, shared with `worker`) and
documented in both `.env.example` files, by the branch that adds it. Branch
1 also forwards the seven `AI_VISION_*` settings that are missing today. A
test in `backend/config/tests/test_compose_files.py` compares the setting
names with the compose file, so a missing one fails CI.

24 000 characters is about 6 000 tokens, sized for a local model with an
8k–16k context. The owner raises it for a larger one.

### D14 — Audit
`attachments.added`, `.trashed`, `.restored`, `.expired`, `.purged`,
`.used_in_message`, `.saved_to_knowledge`. Metadata: ids, kind, content type,
size, sha256, page and character counts, `cloud_allowed`, retention days,
approval id. Never the label, title, text or bytes. The parser's error text
is discarded, because it can quote the file. Tests use one marker string in
the file name, text and picture metadata and search audit rows, logs, usage
rows and the approval card for it.

### D15 — Frontend (branches 3–5)
- **Composer** (`frontend/src/components/chat/Composer.tsx`): a paperclip
  button "Ekle", drag and drop on the chat column, paste of a picture. Plain
  text paste is unchanged. Each file is uploaded at once and shown as a chip
  with name, size, state and "Kaldır". Sending waits for uploads and still
  needs text.
- **Pictures** are re-encoded in the browser to at most 2 048 px before
  upload. This needs a new `frontend/src/lib/attachments/encode-picture.ts`:
  Workshop's encoder may be imported only by two named Workshop files
  (`frontend/src/components/workshop/drill.test.tsx:258-265`), and that drill
  is a security test this phase does not touch. HEIC that the browser cannot
  decode gets a fixed message and no upload.
- Previews come from the BFF picture route after upload. No data or object
  URLs.
- **Cloud switch** per attachment, off by default: "Bulut modeli görebilir".
  It is disabled with a reason when no cloud row could serve it, and resets
  for each message.
- **Privacy notice** (D6) as a dialog with "Yeni sohbette sor", "Devam et"
  and "Vazgeç"; focus starts on the first.
- **Message bubble**: thumbnails and document chips, "Tekrar ekle", "Bilgi
  tabanına ekle" (branch 5), "Ek silindi", the truncation notice and "bulut
  izinli" where it applies. Labels are plain text.
- A refused send restores the text and the chips.
- **Trash**: `TrashView` gains "Sohbet ekleri" with restore and the gated
  permanent delete; the purge card shows a count.
- **BFF**: `/api/attachments/…` routes, shaped like Workshop's proxies
  (streamed size count, origin check, multipart only, type sniffed on the way
  out). Its size ceiling tracks the PDF limit's upper bound. The message
  route passes the new fields through unchanged.
- **Accessibility**: the button opens a labelled file input; drag and drop is
  an extra, never the only way; upload states are in a polite live region;
  chips are a list; every control has a name; focus moves to the next chip
  after "Kaldır"; no state by colour alone. Component tests run `axe-core`,
  which is already a dev dependency.

## Threat model

| Threat | Answer |
|---|---|
| Instructions in a document or picture | fenced or described as data (D4); no tools, router, card or fetch in the turn |
| The answer carries data out | no remote images are rendered; a link needs the owner's click. Residual, as for web reads today |
| Instructions survive into a later turn | only as Friday's answer text; the router never sees history; later fetches need the owner's words |
| Attachment text becomes memory | extraction needs an owner quote; a local attachment stops extraction entirely |
| A hostile PDF hangs or bloats the server | a limited, killed child, one at a time (D8) |
| A hostile picture | closed grammar, never decoded on the server |
| A private picture reaches a cloud model | `local_only` unless allowed for that attachment in that message; fails closed; `attachment_locality` checks it |
| Location or camera data | removed by the sanitiser before storage |
| File names leak | the label is kept out of prompts, audit, logs and cards |
| Another user's file | `for_actor()`, 404; personal workspace only |
| Cost runaway | per-message and per-day caps, `max_tokens`, budget, nothing re-sent |
| The disk fills | storage cap, retention, trash purge |
| A stored file attacks the browser | pictures only, re-checked, sandboxed headers; PDFs are never stored or served |

## Branches (each APPROVED by an independent Sonnet 5 reviewer before merge into `integ/phase-13`)

| # | Branch | Scope | Needs |
|---|---|---|---|
| 0 | `docs/p22-brief` | this brief, ADR-028 | — |
| 1 | `feat/p22-attachment-store` | D1, D2, D7, D10 storage, purge, settings | 0 |
| 2 | `feat/p22-attachment-turns` | D3–D6 | 1 |
| 3 | `feat/p22-chat-attachments-ui` | D15 except PDF and knowledge | 2 |
| 4 | `feat/p22-pdf-text` | D8, PDF in the picker | 1 (UI part: 3) |
| 5 | `feat/p22-attachment-knowledge` | D9 and its UI | 3 (PDF form: 4) |
| 6 | `chore/p22-closeout` | e2e, runbook, docs | all |

Branches 2 and 4 can run in parallel: 2 owns `assistant/` and `ai_core/`, 4
owns `attachments/pdf*.py`. Both edit settings, compose and `preflight.py`;
the later merge rebases. If branch 4 is dropped, 5 and 6 proceed without
PDF.

### 1. `feat/p22-attachment-store`
Acceptance: upload of PNG, JPEG, `.txt` and `.md`; stored bytes have no
metadata; each refusal code; `Content-Length` and chunked bodies over the
cap store nothing; caps hold under two concurrent uploads; a wrong extension
or MIME type → 415; label cleaning (path, control and right-to-left
characters, length); picture headers; trash, restore, expiry, both
retention rules and the gated purge; the D10 matrix; the marker test (D14);
compose and `.env.example` tests, including `AI_VISION_*`; import contracts;
kernel-only job green. `ATTACHMENTS_ENABLED=false` → 404 on every route while
retention still runs.

### 2. `feat/p22-attachment-turns`
Acceptance (gateway mocked):
- a picture turn makes exactly one call, `chat.vision`, non-streamed, with
  the picture; a document turn one streamed `chat.document`; both together
  one `chat.vision` with the block;
- spies on the router, skill match, voice and home routes, connector read
  and follow-up are never called, even when the document says "görev
  ekle", "bunu hatırla" or names a URL;
- a fence-closing string, invisible characters and a 200 000-character
  document stay inside the block and the cap;
- no consent → `local_only` and `personal_data` true, conversation marked
  first; all consented → neither, nothing marked; mixed → local;
- 409 without the acknowledgement or without a row leaves zero messages, no
  marking and zero usage rows; a row lost after the check gives the SSE code
  and one final usage row;
- the next turn's messages contain no bytes, text or label, only the marker
  line;
- budget refusal, `no_ceiling`, all-local never refused; purpose coverage and
  compression classification tests;
- a turn without attachments sends byte-identical gateway arguments to today
  (snapshot); the facade, Telegram, CLI and node voice are unchanged.

### 3. `feat/p22-chat-attachments-ui`
Acceptance (vitest): button, drop and paste; text paste unchanged; chips,
remove, upload failure; consent off by default and reset after sending; the
privacy dialog and its three outcomes; restore after refusal; retry keeps
attachments; a hostile label is literal text; no data or object URL; the
encoder's limits; BFF size, origin and type checks; keyboard-only use; the
Workshop drill unchanged and green.

### 4. `feat/p22-pdf-text`
Acceptance: text from a small corpus built in the test (Turkish characters,
several pages); every D8 result; a child that sleeps, spins, allocates,
writes a file, floods stdout or exits with garbage, each bounded and mapped;
no child left alive afterwards; empty environment in the child; `pypdf` not
in `sys.modules` of the parent; the lock; `attachment_pdf` preflight; the pin
is exact. No live download of sample files.

### 5. `feat/p22-attachment-knowledge`
Acceptance: private by default and never embedded; `normal` without
`confirm_cloud` → 409, nothing created; with it, normal ingestion; duplicate,
picture, foreign and trashed ids; purging the attachment leaves the knowledge
document; audit without title; dialog texts; the knowledge page's PDF path.

### 6. `chore/p22-closeout`
Backend e2e `backend/assistant/tests/test_attachments_e2e.py` (gateway
mocked): picture with GPS data → local answer → follow-up without the picture
→ re-attach with consent → hostile document → PDF → knowledge → trash →
approved purge. Playwright `frontend/e2e/attachments.e2e.ts` with the fake
provider: attach, paste, privacy dialog, answer, reload, re-attach, save to
knowledge, trash. Runbook `docs/runbooks/attachments.md`; ADR-028 "Closeout";
MASTER_PLAN and §G. All CI jobs green and every doc link resolves.

## Tests (every branch)
- Permission matrix (D10), forged ids, company workspace.
- No test calls a real model; the network guard is on.
- **Kernel-only CI:** this phase is all kernel, so the
  `backend-kernel-only` job runs every test of it; nothing may name
  `apps.modules`.
- Migrations additive and reversible; `makemigrations --check`.
- `uv run ruff check . && uv run ruff format --check . && uv run
  lint-imports && uv run pytest`, `make test-kernel-only`, frontend lint,
  type-check and `vitest`.

## Owner steps
1. **Review ADR-028.** Four points need a decision; the default applies
   until changed:
   - add `pypdf` as a dependency (default: yes, contained, branch 4);
   - a local attachment marks the conversation private for good (default:
     yes, after a confirmation);
   - used attachments go to the trash after 90 days (default: yes);
   - budget 2 USD a day, 10 USD a month (default: yes).
2. **Local vision row.** Run an OpenAI-compatible vision model on this
   machine, then `manage.py set_provider_image_inputs <row> --vision on`, and
   allow the row for personal data. Without it, picture questions need cloud
   consent. Friday downloads no model.
3. **Cloud vision row** (optional): flag it after checking its price.
4. Ask about one picture and one PDF; read the usage rows. A cloud call costs
   money.
5. Check for a new `pypdf` release monthly (runbook).

## Deferred
- A picture on a Workshop **change** call. It is a different app, card and
  budget, and shares no code with this phase beyond the gateway path 7b
  already has.
- Streaming picture answers; keeping a picture in view across turns.
- OCR and scanned PDFs; pages as pictures; docx, xlsx, HTML, WebP, HEIC.
- Attachments from Telegram, email or voice; company workspaces.
- `/öğren` from a file; knowledge pictures; a warning for secrets in text
  saved to knowledge; `personal_data` on the knowledge embedding call.
- Attachments for agents, flows and tools.

## Go / no-go (owner)
After two weeks: at least ten attachment turns, half of them useful without
re-asking; `attachment_locality` PASS throughout; zero tool, task or approval
rows whose source message has an attachment; no budget overrun; no PDF child
left running; storage under half the cap. **No-go:**
`ATTACHMENTS_ENABLED=false`, or only `ATTACHMENT_PDF_ENABLED=false`.

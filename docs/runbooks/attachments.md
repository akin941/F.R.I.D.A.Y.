# Runbook — Chat attachments (Phase 22)

Status: written with `chore/p22-closeout` (2026-12-19), after the feature
branches of Phase 22 merged into `integ/phase-13`. ADR-028 is **Proposed**; it
becomes Accepted on your review. The design is in
`docs/prompts/phase-22-attachments/brief.md` (D1–D15) and
`docs/adr/ADR-028-chat-attachments.md` ("As landed" notes, "Closeout"); the PDF
library's record is `docs/mcp/dependencies/attachments.md`.

No implementing agent called a real model, flagged a provider row or installed
a model for this phase.

Contents: 1 read this first · 2 what it does · 3 owner steps · 4 settings ·
5 limits · 6 preflight rows · 7 error codes · 8 trash and retention ·
9 off switch and rollback · 10 go/no-go · 11 test evidence.

## 1. Read this first

1. **Out of the box an attachment is not answered locally.** That needs a
   model on this machine: a *vision* model for pictures, a *chat* model for
   documents. None is installed by default and Friday downloads none. Until one
   runs, a file is answered only if you turn on "Bulut modeli görebilir" for
   **every** file of the message, each time, and a suitable cloud model exists
   (§3). Otherwise Friday refuses; it never falls back to the cloud.
   (With `AI_FAKE_PROVIDER=true`, the development default of `make up`, every
   file gets a fixed sample answer and `attachment_models` passes. That is not
   a model.)
2. **A file sent without that consent makes the conversation private for
   good.** Friday asks first and says what changes. It cannot be undone.
3. **On macOS outside the container the PDF reader has no memory limit.**
   macOS refuses the limit (`RLIMIT_AS`); CPU time, wall clock, file and output
   limits still apply, and preflight warns. The normal Docker stack runs on
   Linux, where every limit must be in force or no PDF is read.
4. **After a dropped connection during a long answer, "Tekrar dene" can stay
   hidden for up to 10 minutes.** The first call may still be running, and a
   retry would store the question again. If its answer arrives, it appears by
   itself.
5. **The note "Belgenin tamamı modele verilmedi…" under an answer is gone after
   a reload.** It is sent with the answer and not stored. What stays is "Belge
   uzun: yalnızca baş kısmı saklandı." on a file that was cut when it was
   uploaded.

## 2. What it does

- **In the chat** ("Ekle", drag and drop, or paste a picture): PNG, JPEG,
  `.txt`, `.md` and `.pdf`, up to 4 files with one typed question. The browser
  redraws a picture to at most 2 048 px; the server removes its metadata
  (location, camera, comments) before storing it.
- **The answer** comes from one model call that can only read and answer: no
  tool, task, approval card, skill, connector or memory can come out of it. The
  text of a file is marked as untrusted data. It can still make an answer
  wrong, or put a link in it: judge it as you would a web page.
- **Later questions do not see the file.** Friday's answer stays in the
  conversation, the file does not. "Tekrar ekle" under the old message attaches
  it again, with consent off.
- **"Bilgi tabanına ekle"** copies a document's text into the knowledge base.
  "Özel" (the default) stores it without using it in answers. "Normal" lets it
  be used and needs a second confirmation, because its text can then reach
  cloud models. Passwords and keys in the text are **not** removed. The copy is
  independent: deleting the attachment leaves it.
- **On the knowledge page** "Dosya yükle" also takes a PDF. Its text goes
  through the same dialog. The uploaded attachment goes to the trash whether
  you save or cancel.
- A PDF file itself is never kept, only its text. Scans without text and
  encrypted PDFs are refused.

## 3. Owner steps

Commands run in the web container, for example
`docker compose -f deploy/docker/compose.yml exec web uv run python manage.py …`.

1. **Review ADR-028.** Four points use a default until you decide otherwise:
   the `pypdf` dependency (in use, contained); the permanent private mark after
   a local attachment (on, after a confirmation); used attachments go to the
   trash after 90 days; a budget of 2 USD a day and 10 USD a month.
2. **Install the update.** Four additive migrations (`attachments` 0001,
   `assistant` 0021 and 0022, `ai_core` 0026). Run `make preflight` and read the
   `attachment_*` rows (§6).
3. **A local model** (recommended; you install and run it):
   - *documents:* any local chat row that is allowed for personal data, such as
     `ollama-local` (created when `OLLAMA_API_KEY` is set);
   - *pictures:* a row whose model reads pictures, served by an
     OpenAI-compatible server on this machine. From the container its address is
     `http://host.docker.internal:<port>/v1`. Add the row in the admin (Model
     providers) with that address and the model's name. Then:
     `set_provider_locality <row> --local`,
     `set_provider_personal_data <row> --allow`,
     `set_provider_image_inputs <row> --vision on`.

   `attachment_models` PASS means both kinds have a local model.
4. **A cloud model for pictures** (optional, costs money): check that the model
   accepts pictures and what they cost, enter the row's prices in the admin
   (a row without a price is skipped), then
   `set_provider_image_inputs <row> --vision on`. It sees a picture only with
   your consent for that picture in that message. In a conversation that is
   already private it is used only if the row is also allowed for personal data,
   and never in one that holds a file you kept from the cloud.
5. **Try it:** ask about one picture and one PDF, and read the `chat.vision`
   and `chat.document` usage rows. A cloud call costs money.
6. **Review `pypdf` every month** (`docs/mcp/dependencies/attachments.md`).
   Preflight warns 45 days after the last review.
7. **Go/no-go** after two weeks (§10).

## 4. Settings

In `deploy/docker/.env`; all are forwarded by `deploy/docker/compose.yml`.
Restart after a change. A value outside its range stops the start.

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `ATTACHMENTS_ENABLED` | `true` | — | the whole feature (§9) |
| `ATTACHMENT_TEXT_MAX_BYTES` | 1 000 000 | 1 000–5 000 000 | size of a `.txt` or `.md` file |
| `ATTACHMENT_TEXT_MAX_CHARS` | 200 000 | 10 000–250 000 | characters stored per document; the rest is cut |
| `ATTACHMENTS_PER_DAY` | 100 | 1–500 | uploads per day, trashed ones included |
| `ATTACHMENT_STORAGE_MAX_MB` | 256 | 16–4 096 | storage, trash included |
| `ATTACHMENT_UNATTACHED_HOURS` | 24 | 1–168 | an unsent file moves to the trash |
| `ATTACHMENT_RETENTION_DAYS` | 90 | 1–3 650 | a sent file moves to the trash |
| `ATTACHMENT_MAX_PER_TURN` | 4 | 1–8 | files per message; pictures also within `AI_VISION_MAX_IMAGES` |
| `ATTACHMENT_TURN_MAX_CHARS` | 24 000 | 2 000–200 000 | characters of all documents the model sees in one message; fits an 8k–16k context, raise it for a larger one |
| `ATTACHMENT_VISION_TIMEOUT_READ` | 180 s | 30–600 | how long a model may be silent (pictures and documents) |
| `AI_BUDGET_ATTACHMENTS_DAILY_USD` / `_MONTHLY_USD` | 2 / 10 | ≥ 0 | set the `attachments` budget once; later edit the row in the admin |
| `ATTACHMENT_PDF_ENABLED` | `true` | — | reading of new PDF files |
| `ATTACHMENT_PDF_MAX_BYTES` | 10 485 760 | 65 536–20 971 520 | size of a PDF |
| `ATTACHMENT_PDF_MAX_PAGES` | 100 | 1–300 | pages |
| `ATTACHMENT_PDF_TIMEOUT_SECONDS` | 15 | 5–30 | time to read one PDF |
| `ATTACHMENT_PDF_MEMORY_MB` | 512 | 256–1 024 | memory of the reader (Linux) |

The size of a picture and the number per call follow the `AI_VISION_*`
settings. The trash is emptied after `TRASH_RETENTION_DAYS`.

## 5. Limits

- The owner's web chat in the personal workspace only. No Telegram, e-mail,
  CLI, MCP, voice or node; no flow or agent; no company workspace. `/öğren` and
  `/skill` messages take no files.
- No OCR, no pictures out of a PDF, no Word, Excel, HTML, GIF or zip. HEIC and
  WebP work only if the browser can decode them.
- One PDF is read at a time on the whole install.
- A picture answer appears all at once. "Durdur" hides it; the call goes on and
  still costs.
- Friday's answer about a local file stays in the conversation, so from that
  message on only models on this Mac answer there, also about files you would
  allow for the cloud. Without a local model, start a new conversation. Another
  chat that searches old chats does not find this one (your own search box does),
  and neither does an MCP client.
- The PDF reader is a separate process with limits, not a sandbox: it runs as
  the same user in the same container.

## 6. Preflight rows

All read-only, without a model call.

| Row | Meaning |
|---|---|
| `attachment_storage` | WARN from 80 % of the storage cap: empty the trash or raise the cap |
| `attachment_beat` | FAIL: a retention task is not scheduled; restart beat |
| `attachment_models` | WARN: no local model for pictures or documents (§3 step 3). Expected on a fresh install |
| `attachment_locality` | **FAIL: a local-only file reached a model that is not local.** Set `ATTACHMENTS_ENABLED=false` and find out why |
| `attachment_effects` | **FAIL: a message with a file started something** (task, card, route, follow-up). As above |
| `attachment_pdf` | reads a built-in PDF. FAIL: it could not. WARN: PDF is off, the version is not the pinned one, the review is over 45 days old, a limit is missing (macOS), or another PDF was being read |

## 7. Error codes

The page shows Turkish text for each.

| Code | Meaning / what to do |
|---|---|
| `attachments_disabled` | the feature is off |
| `attachment_personal_only` | not the personal workspace |
| `attachment_not_found` | trashed, deleted or not yours; add the file again |
| `attachment_unsupported_type` | not an accepted type, the type and extension disagree, or PDF is off |
| `attachment_too_large` | over the type's size limit |
| `attachment_invalid` | the file could not be read; the page names the reason (encrypted, scan without text, too many pages, too complex, damaged, not UTF-8, …) |
| `attachment_daily_cap` / `attachment_storage_full` | §4; permanently delete trashed files to free space |
| `attachment_busy` | another PDF is being read; try again in a moment |
| `attachment_not_supported_here` | not a typed question in the web chat |
| `attachment_too_many` | over the files per message |
| `attachment_private_ack_required` | Friday asks before the conversation becomes private |
| `attachment_vision_required` | no allowed model reads pictures (§3 steps 3 and 4) |
| `attachment_local_model_required` | no local model for a document sent without consent |
| `attachment_personal_model_required` | the conversation is private and no model is allowed for personal data |
| `conversation_local_only` | the conversation holds a file you kept from the cloud and no local model answers; start a new one |
| `attachment_model_cooling` | the model failed several times; wait a minute |
| `budget_exceeded` | a budget window is spent; local calls are never refused |
| `timeout` | no answer within the read timeout. A cloud call may still be billed |
| `attachment_not_a_document` | pictures cannot go into the knowledge base |
| `attachment_cloud_confirm_required` | "Normal" knowledge needs the second confirmation |

## 8. Trash and retention

- "Kaldır" on a file that was not sent moves it to the trash. Unsent files
  follow after 24 hours, sent ones after 90 days, checked hourly.
- "Sil" on a file of a stored message asks first, then moves it to the trash.
  The file is gone from every message that used it, in all conversations, and
  cannot be sent again until it is restored. The same file waiting in the
  message being written is marked and has to be removed. Friday's answers and a
  copy saved to the knowledge base stay.
- `/trash` lists them under "Sohbet ekleri". "Geri yükle" brings a file back
  with a full new period.
- A trashed file is deleted after `TRASH_RETENTION_DAYS`, or sooner with
  "Seçilenleri kalıcı olarak sil" and your approval on `/approvals`. The card
  shows a count and content hashes, never file names. The message then says
  "Ek silindi".
- Nothing is deleted to make room.

## 9. Off switch and rollback

- **Only PDF:** `ATTACHMENT_PDF_ENABLED=false`. New PDFs are refused; text of
  earlier ones can still be sent.
- **Everything:** `ATTACHMENTS_ENABLED=false`. Uploads and messages with files
  are refused, ordinary chat is unaffected, and retention keeps emptying the
  store.
- Both need a restart. Going back to older code is safe without reversing the
  migrations. Reversing them deletes the files for good: back up first.
- **No rollback undoes** a conversation's private mark or restores the memories
  it archived. Knowledge documents made from files stay.

## 10. Go / no-go (owner)

After two weeks: at least ten messages with files, half of them useful without
asking again; `attachment_locality` and `attachment_effects` PASS throughout;
no budget overrun; no PDF reader left running; storage under half the cap.
**No-go:** §9.

| Period | Messages / useful | `attachment_locality` / `_effects` | Overruns | Reader left running | Storage | Result |
|---|---|---|---|---|---|---|
| | | | | | | |

`docker compose -f deploy/docker/compose.yml exec web sh -c 'grep -l pdf_child /proc/[0-9]*/cmdline'`
lists running readers (the check's own processes show up too).

## 11. Test evidence (no network, no real model)

- `backend/assistant/tests/test_attachments_e2e.py`: one story over the owner's
  routes, with doubled model adapters and the real PDF process. Also runs in the
  kernel-only CI job.
- `frontend/e2e/web-attachments.e2e.ts` (Playwright, fake provider), in CI's
  `e2e` job. It was not run on the owner's machine at closeout.
- Per branch: `backend/attachments/tests/`,
  `backend/assistant/tests/test_attachment_*.py`,
  `frontend/src/components/chat/ChatAttachments.test.tsx`,
  `frontend/src/components/knowledge/`.

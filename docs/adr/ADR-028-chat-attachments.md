# ADR-028: Chat Attachments — Pictures and Documents as Untrusted, Local-First Input

## Status
Proposed 2026-12-19 — written with the Phase 22 brief
(`docs/prompts/phase-22-attachments/brief.md`) and committed with it on
`docs/p22-brief`. Each implementing branch adds an "As landed" note to the
decision it implements. Becomes Accepted on the owner's review after the
Phase 22 closeout. Revised the same day after the brief's independent review
(picture-call timeout, full disclosure before marking, dependency governance,
error reports). Builds on ADR-001, ADR-002, ADR-003, ADR-005, ADR-009,
ADR-010 decision 5 (`personal_data`), ADR-012, ADR-015, ADR-016, ADR-021
decision 1 and ADR-027 decisions 3–5. Decision 6 was amended on 2026-12-24
(Phase 23: a conversation with a file kept from the cloud stays local). Amends none of them; decision 9 is not
limited to attachments: it applies to the whole install.

## Context
The owner can type to Friday but cannot show it anything. Phase 7b added
picture input to the gateway, and only Workshop uses it. The knowledge base
accepts text and Markdown files, not PDF.

Five facts shape the decisions:

1. **Attachments are untrusted.** A PDF or screenshot often comes from
   someone else. Friday has no taint flag; ADR-021 contains untrusted text by
   structure (fenced, no tools in that completion, router blind to it).
2. **Attachments are personal.** A photo or a letter is more sensitive than
   most typed text.
3. **The history is re-sent on every turn**, so anything kept in it is paid
   for, and exposed, again and again.
4. **The gateway refuses pictures on a streamed call.**
5. **Parsing PDF safely is hard.** Every parser has a record of hostile files
   that hang it or exhaust memory.

## Decision

1. **A kernel app `attachments`** stores files, cleans them and handles trash
   and retention. `media` is closed by contract and is about generated
   pictures. `attachments` may import `core`, `workspaces`, `accounts`,
   `audit`, `ai_core` and `knowledge`; only `assistant`, `tools.purge` and
   `ops` may import it. The link to a message belongs to `assistant`.

   *As landed (branch 1, `feat/p22-attachment-store`):* as decided, held by
   two import contracts. `tools.purge` got the key `attachment_ids`; its card
   shows content hashes, never file names.

2. **Store only what is needed.** Pictures: PNG or JPEG, rewritten by the
   stdlib sanitiser, never decoded. Documents: their text; the PDF file is
   discarded. The file name is a label for the owner and never enters a
   prompt, audit row, log or approval card. Personal workspace, owner, web
   channel only. Deletes are trash moves; unused files expire after 24 hours
   and used ones after 90 days, through the trash.

   *As landed (branch 1):* PNG, JPEG, `.txt` and `.md`; PDF waits for branch
   4a. The extension and the declared type must agree, then the bytes decide.
   Both retention windows also count from a restore, so a restored file is not
   trashed again by the next sweep. The storage cap counts the content held
   (picture bytes and text), trash included. Retention and the trash purge run
   even when `ATTACHMENTS_ENABLED=false`.

3. **Consent is per attachment and per message.** Cloud use is off by
   default, recorded on the message link, and never carried to another message;
   retrying the same message repeats its choice.

   *As landed (branch 2, `feat/p22-attachment-turns`):*
   `assistant.MessageAttachment`, written with the message, the mark and the
   audit rows in one transaction. One attachment without consent makes the
   whole message local-only. `cloud_allowed` is therefore the owner's consent
   for one file, not where the call went: in a mixed message a file can have
   `cloud_allowed: true` although it stayed local. The audit row
   `attachments.used_in_message` records both, `cloud_allowed` and
   `local_only` (the limit the whole call ran under).

   *As landed (branch 3, `feat/p22-chat-attachments-ui`):* the composer keeps
   consent on the file chip only: off for every file, also one added again from
   an old message, gone once the message is sent, and reset when another
   conversation is opened. "Tekrar dene" repeats the old message's choices and
   says how many files may go to the cloud. The answer to the private-
   conversation question is never kept: it goes out once, with the message it
   was asked about. Model notices from `/status` only advise; the server
   decides.

4. **An attachment turn only reads and answers.** It skips the router, voice
   and home routes, skills, connectors, drafts and follow-ups. Document text
   is fenced and capped, last in the system message. No new taint mechanism
   is introduced; the turn simply has no step that could act.

   *As landed (branch 2):* `assistant/attachment_turns.py`. Control and
   format characters (bidi overrides included) are removed from document text
   when the block is built; the stored text keeps them.

   An attachment turn creates no memory extraction job, with or without
   consent: consent covers one call, and extraction would be a second one,
   possibly on another cloud row, that reads an answer derived from the file.
   The extraction cursor moves past the turn, so a later turn's job does not
   read it either; this holds for a failed or interrupted answer too. An
   earlier message that no job had covered yet is skipped with it.

5. **Two purposes, one budget.** `chat.vision` (not streamed; the answer is
   one SSE chunk) and `chat.document` (streamed), both capped at 2 048 output
   tokens and covered by an `attachments` budget. Every call writes
   `ModelUsage` rows as usual. Both have a longer read timeout
   (default 180 s), are not retried on the same row after a timeout, and send
   status events while they wait. Without consent every candidate row is
   local, so no retry or fallback reaches the cloud.

   *As landed (branch 2):* such a timeout does not count towards the row's
   cooldown. It says the request was heavy, not that the row is down, so a
   slow picture never takes a local model away from ordinary chat; other
   errors count as before. The helper thread looks at a cancel flag while it
   waits for room in its queue, so a reader that left cannot hold it. Tests of
   the thread use committed rows (`django_db(transaction=True)`); all others
   run its work inline.

6. **Local first, and never re-sent.** Without consent the call is local-only
   and personal, fails closed when no such model exists, and marks the
   conversation personal and private. That mark is permanent. It
   archives memories learned from the conversation, forgets its experience
   source and limits later turns to rows allowed for personal data. The owner
   sees all of this, with counts, and confirms before anything is stored.
   Later turns see only Friday's answer and a line saying attachments
   existed. Asking again means attaching again.

   *As landed (branch 2):* whether consent would help depends on the
   conversation: in a personal one only cloud rows allowed for personal data
   count. The 409 therefore carries `cloud_consent_helps`, and
   `GET /status?personal_data=true` answers for such a conversation. All
   checks run before anything is stored. The line for later turns comes from
   `Message.attachment_counts` (kinds and numbers only). A forked conversation
   copies it, but neither the files nor their links.

   *Amended 2026-12-24 (Phase 23 branch 2):* "limits later turns to rows allowed
   for personal data" stopped being enough once a cloud brain may have that
   permission: Friday's answer about the file is part of the history, so the next
   turn would have sent it out. A message with a file without consent now also
   sets `Conversation.local_only`, in the transaction that stores the message.
   It is one-way, comes from the stored consent and never from a request, and a
   fork inherits it. From then on every gateway call of that conversation is
   `local_only`: chat, router, drafts, connector arguments, retrieval embeddings,
   skill match, trust check, follow-ups, delegated agents and speech output. A
   later file is answered locally too, whatever its consent. Titles are no model
   call, and a private conversation gets no extraction. The owner is asked before
   this also in a conversation that was already personal.
   With no local model the turn ends with `conversation_local_only`: the
   conversation holds a file kept from the cloud, start a new one. Migration
   `assistant` 0023 marks existing conversations from the stored consent; a
   forked copy, whose consent is not stored, is marked as well.
   *Readers from outside the conversation:* past-chat search returned its text to
   any other conversation, and so to the cloud. `assistant.search` now leaves
   `local_only` conversations out unless the caller asks for them; only the
   owner's own search page and a chat that is itself `local_only` do. The MCP
   server's `session_search` never does, because its client has its own model. A
   chat that searched is told that conversations kept on this Mac were left out.
   The other readers were walked. The memory extraction and the experience
   collector skip a private conversation, which a `local_only` one always is; a
   fork inherits the mark; the trust check, follow-ups, delegated agents, voice and
   channels run inside the conversation with its limits. Digests, probes, flows,
   the harness, knowledge, the Workshop, exports and the vault mirror read no
   messages. The owner's own clients still show the conversation
   (web, and a CLI token of theirs). `test_every_reader_of_messages_is_known` lists
   each place that touches message rows and fails when a new one appears.
   A local model that only pauses after errors is not called missing: the turn ends
   with `attachment_model_cooling`. The composer knows `local_only` and says before
   sending that consent changes nothing or that a new conversation is needed.
   *Not covered:* the owner's own new words are transcribed as before (they are
   not history). Task, card and reminder drafts and the arguments of a read (such as
   a web search) are written from the new message alone, never from the history, but
   once made they are ordinary records or requests. And a client that sends an old conversation's text to the
   stateless `friday-lite` model decides that itself.

7. **PDF through a contained child process.** `pypdf`, pinned exactly, runs
   only in a separate process with an empty environment and limits on CPU
   time, memory, files, wall clock, pages and output, one at a time.
   Encrypted files and scans without text are refused. PDF is
   droppable and has its own off switch. The dependency has a governance file
   and a dated review that preflight checks.

   *As landed (branch 4a, `feat/p22-pdf-text`):* as decided
   (`attachments/pdf.py`, `attachments/pdf_child.py`). The child reads every
   limit back and stops, without reading the file, when one is not in force;
   only the memory limit may be missing, and only on macOS. The parent reads
   the child's output up to the cap as it arrives, because `communicate()`
   alone would buffer a flood in the web process. The child hides
   `cryptography` from pypdf and stops at a declared encryption, so not even
   the empty password is tried.
   With `ATTACHMENT_PDF_ENABLED=false` new PDF files are refused; a PDF stored
   earlier is plain text by then and can still be sent with a message.

   *As landed (branch 4b, `feat/p22-pdf-ui`):* the composer offers `.pdf` only
   when `/status` says `pdf_enabled`. The BFF takes up to 20 MiB for a `.pdf`
   and 5 MiB for other files, the ceilings of the backend's own limits. After
   a broken stream the chat page looks for the stored reply for up to 600 s,
   the most `ATTACHMENT_VISION_TIMEOUT_READ` allows, before it offers "Tekrar
   dene", because a retry stores the question again.

8. **Knowledge by the owner's click.** An attachment's text becomes a
   knowledge document only through the existing knowledge service, private by
   default. Making it retrievable needs a second confirmation, because its
   text may then reach cloud models. ADR-012's scrubber covers ambient
   sources, not owner uploads; it does not run here, and the dialog says so.

   *As landed (branch 5, `feat/p22-attachment-knowledge`):*
   `attachments.services.save_to_knowledge` holds the attachment's row lock
   until the copy is stored, so a file trashed at the same moment is either
   copied whole or not found. Without `confirm_cloud` the answer is 409 and
   nothing is created. The audit row `attachments.saved_to_knowledge` names
   the document's id and the choice, never the title. A `normal` copy is
   embedded like any other knowledge document, also when the file came from a
   private conversation: the second confirmation is what allows that. The
   knowledge page sends a PDF through the attachment store and the same
   dialog, then moves the file to the trash, because only its text was wanted.

9. **Error reports carry no local variables and no request bodies.** Sentry's
   `include_local_variables` is turned off for the whole install, because
   frames on these paths hold file content. `max_request_body_size` is
   `"never"`, because the SDK attaches small JSON bodies (the chat message)
   even with `send_default_pii` off.

   *As landed (branch 1):* `SENTRY_OPTIONS` in `config/settings/base.py`, used
   by the only `sentry_sdk.init` call. Its hooks (`core/error_reports.py`)
   also drop what other integrations attach: query strings, request headers,
   outgoing URLs beyond the host, subprocess command lines, log arguments,
   `sys.argv`, span data and Redis keys. Of an exception or log message the
   first line stays, without quoted parts, reprs and URLs beyond the host; a
   `KeyError` keeps only its type.

   *What can remain:* the unquoted words of that line. Text that code puts
   into a message without quotes, part of a value that itself contains quote
   marks, or a literal in raw SQL would be sent, so code must not put content
   there. Request paths, types, stack traces and SQL without parameters are
   sent on purpose.

## Closeout (`chore/p22-closeout`, 2026-12-19)
Status stays **Proposed** until the owner's review (runbook
`docs/runbooks/attachments.md` §3 step 1). The four points the brief left to the
owner run on their defaults; no decision has been recorded.

- **Backend e2e.** `backend/assistant/tests/test_attachments_e2e.py`, one story
  over the owner's routes with doubled model adapters and the real PDF child: a
  JPEG with GPS data, stored and served without it → a local answer after the
  question → a follow-up without the picture → the picture again with consent
  (still local in the private conversation, cloud in a new one) → a hostile
  document that starts nothing, also on the next turn → a PDF → its text into
  the knowledge base, private → trash → approved purge. No audit, usage or
  approval record holds a name or content.
- **Browser e2e.** The brief named a new file, `attachments.e2e.ts`.
  The branches had already written most of that flow in
  `frontend/e2e/web-attachments.e2e.ts`, so the closeout extends that one
  (re-attach, paste, trash and restore) instead of adding a second that would
  repeat its setup. It trashes a file that was not sent, and since the
  follow-up below also a sent one.
- **Fixed here.** After a PDF was saved on the knowledge page nothing said so
  and focus was lost: a polite live region now does, and focus goes to "Yeni
  belge". The hint there says what happens to the upload. The e2e note is unique
  per run, so a CI retry is not refused as a duplicate.
- **Known limits, accepted:** no file is answered locally until the owner
  installs a local model; on macOS outside the container the PDF child has no
  memory limit; "Tekrar dene" can stay hidden for up to 10 minutes after a
  dropped long turn; the note that a document was cut *for the turn* is sent
  with the answer, not stored, and is gone after a reload.
- **Follow-up.** At closeout a file that was sent could be trashed only through
  the API or by retention. Its card now has "Sil": a confirmation, then the
  same reversible trash move (ADR-009). The backend did not change.
- **Not changed.** Decisions 1–9 stand as landed. No new dependency, setting,
  migration, host or port in this branch.

## Consequences
- The owner can ask about a picture or a letter without it leaving the
  machine, provided a local vision model runs. Without one, Friday refuses
  and explains; it never falls back to the cloud.
- A conversation with a local attachment becomes private for good. This costs
  some memory learning; the notice offers a new conversation instead.
- Follow-up questions about a picture need a re-attach. That is less
  convenient and keeps cost and exposure predictable.
- Friday's answer about a local picture stays in the history, so that
  conversation never uses a cloud row again (amended in Phase 23). Without a
  local model it cannot go on.
- A hostile document can still make an answer wrong or place a link in it.
  The owner must judge it, as with web results.
- Error reports lose local variables everywhere, which makes some bugs
  slower to find.
- `pypdf` needs regular updates: OSV lists 69 advisories, 63 from 2026,
  nearly all denial of service.
- The PDF child shares the container's user and network. It limits resource
  abuse; it is not a sandbox against code execution.

## Alternatives considered
- **Extend `media`.** Breaks both of its import contracts.
- **Put attachments in `assistant`.** `tools.purge` could not reach them, and
  the app would own file parsing.
- **A taint flag on the turn or conversation.** Every effect would have to
  check it, and one missed check is a hole. Having no effect step is simpler
  to prove.
- **Keep attachments in view on later turns.** Multiplies cost and exposure,
  and puts untrusted text in turns that can use tools.
- **Cloud by default, or one global switch.** Contradicts ADR-027; consent
  given once is soon forgotten.
- **Streamed picture answers.** Changes the gateway and every adapter for
  appearance only. Can follow later.
- **`pdfminer.six`.** Two 2025 advisories for code execution through pickle.
- **Parsing PDF in the Phase 17 sandbox.** Stronger isolation, but it needs
  the Docker socket in the request path and breaks that app's contract.
- **No PDF at all.** The fallback if the owner rejects the dependency.

## References
- `docs/prompts/phase-22-attachments/brief.md`
- `docs/runbooks/attachments.md`
- `docs/mcp/dependencies/attachments.md`
- `docs/prompts/phase-7b-workshop-followups/brief.md` (image inputs)
- `docs/adr/ADR-021-agent-tools-untrusted-web.md` (untrusted content)
- `docs/adr/ADR-027-workshop-voice-vision-finish.md` (vision, local by default)

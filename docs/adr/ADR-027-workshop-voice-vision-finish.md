# ADR-027: Workshop Voice Drafts, Picture-In and Studio Finish (Pack Routes and Gateway Image Inputs)

## Status
Proposed 2026-12-12 — written with the Phase 7b brief
(`docs/prompts/phase-7b-workshop-followups/brief.md`) and committed with it
on `docs/p7b-brief`. Each implementing branch adds an "As landed" note to
the decision it implements. Becomes Accepted on the owner's review after
the Phase 7b closeout. **Builds on** ADR-026 (Workshop, the first module
pack) and **amends** its decision 3 in one place (decision 7 below: the
frontend drill's single exact-path exception). **Implements the parts of
ADR-023 that the Phase 19 brief deferred** — images as model input
(vision) and one-reference image generation
(`docs/prompts/phase-19-providers-media/brief.md:1017-1019`) — as narrow,
per-row opt-ins; everything else ADR-023 deferred stays deferred. Builds on
ADR-001, ADR-002, ADR-003, ADR-004, ADR-005, ADR-009, ADR-010 decision 5
(`personal_data`), ADR-015 (voice-originated turns read and propose
only), ADR-016 (unattended deny) and ADR-018 (the one direct exception,
unchanged).

## Context
Phase 7 shipped Workshop (ADR-026) and deferred three things to 7b by
name: the voice route ("Friday, bana bir saat mekanizması tasarla" →
`/workshop` with the text prefilled, never submitted), picture /
floor-plan input, and a "studio photograph" finish through ADR-023's
gated `image.generate`.

Four facts shape the decisions:

1. **The wake-route table is kernel code** (`assistant/wake_routes.py`) and
   the kernel may not import a module pack (ADR-002, ADR-026 decision 1,
   enforced by import-linter with no exemption). The only kernel
   registration point today is `ops.extensions` (preflight checks). A pack
   route therefore needs a second registration point — designed once, for
   any future pack.
2. **A voice turn reads and proposes only** (ADR-015), with ADR-018's one
   closed exception for Home Assistant media. A Workshop build spends
   money, so a voice route may at most *prepare* a request; the owner's own
   click on the web remains the only start (ADR-026 decision 5/6).
3. **There is no image-input path in the gateway.** `complete()` takes
   text messages; `generate_image()` takes a text prompt; the Phase 19
   brief explicitly deferred vision and image editing. ADR-003 forbids
   reaching a provider any other way, so picture-in and the finish both
   need the gateway extended — with the same selection, budget, metering
   and `ModelUsage` guarantees as every other call.
4. **The server has no image library** and parses images with the
   standard library only (`ai_core/images.py`). Pictures from a phone carry
   EXIF (often GPS), XMP and other metadata; a floor plan of the owner's
   home is personal data.

## Decision

1. **Kernel vs pack.** The route registration point, the `handoff`
   intent and its card are kernel (`assistant`); image inputs to the
   gateway and input sanitising are kernel (`ai_core`); reference images
   for `image_generate` are kernel (`media`). The Workshop route, drafts,
   references, the `workshop.build_from_image` purpose and the finish are
   the pack's. No new import-linter contract and no `ignore_imports`: every
   new edge is pack → kernel. Every kernel piece is tested in the
   kernel-only CI job (pack physically removed), where the registries are
   empty and nothing changes.

2. **Pack-contributed wake routes, proposal only.**
   `assistant/extensions.py` (mirroring `ops/extensions.py`):
   `register_wake_route(route, *, pack)` from a pack's
   `AppConfig.ready()`. A pack route: is named `<pack label>.<name>`; never
   reuses a kernel route name; has effect `read` or `proposal` and **no
   extra effects** (`direct_home` stays `home.control`'s alone, ADR-018);
   is a code matcher with no phrases (it can never clash with or shadow a
   kernel phrase); is tried after every kernel route (phrase, `tool.*`,
   `home.control`) and before `skill.*` aliases; may return only a `chat`
   reply or a `handoff`; and is isolated (a raising handler is a miss).
   Typed turns are still never routed. A new **code-only** intent
   `handoff` (effect `proposal`; never a router result) carries a closed
   payload — route, a page the route declared, a draft UUID, a
   Friday-authored label — and is rendered as a card linking
   `page?draft=<uuid>`. The owner's words never travel in the payload, the
   event or a URL. Workshop registers `workshop.design` (Turkish and
   English trigger words, a closed list, no model call), which stores the
   cleaned transcript as a `WorkshopDraft` (24 h TTL) in the route's
   `commit()` — after ADR-015's cap keeps the route — and replies with a
   fixed sentence. `/workshop?draft=<uuid>` fills the prompt box and
   **never submits**. With the pack off, or `WORKSHOP_VOICE_ROUTE=false`,
   the route does not exist.

3. **Gateway image inputs, per-row opt-in.** Two provider-row flags,
   `supports_vision` (chat rows) and `supports_image_reference` (image
   rows), default false, read-only in the admin, changed only by the
   audited `manage.py set_provider_image_inputs`; the migration sets them
   only on fake rows. `complete(..., images=(ImageAttachment, …))` (≤ 4,
   no streaming) selects **only** vision rows — primary and fallback —
   with `personal_data` and `local_only` still applied; with none it fails
   closed (`NoProviderAvailable`, `routing_reason="vision_required"`,
   one final row), never as a silent text-only call.
   `generate_image(..., reference_image=…)` does the same with
   `supports_image_reference` (`image_reference_required`). Metering: each
   image adds a configurable worst-case `AI_VISION_TOKENS_PER_IMAGE`
   (1 600) to the input estimate for reservations and budgets (ADR-023);
   a reference row's per-image ceiling must cover its input image. Every
   attempt row and the final row record a `vision` / `reference_image`
   block (type, dimensions, size, sha256) — never bytes; actual tokens and
   cost come from the provider's usage as for any call. Adapters place
   images on the last user message (Anthropic base64 image blocks; an
   OpenAI-compatible `image_url` **data URL** — never a fetchable URL; a
   multipart `images/edits` request on the row's own host for a
   reference). No new host.

4. **Input images: PNG/JPEG, stdlib, metadata stripped, never decoded.**
   `ai_core.images.inspect_input` (PNG/JPEG only, byte, side and pixel
   caps, truncation and trailing-byte refusal, no APNG) and
   `sanitize_input` (a whitelist rewrite: PNG keeps `IHDR PLTE tRNS gAMA
   cHRM sRGB IDAT IEND`; JPEG keeps `SOI`, JFIF `APP0`, Adobe `APP14`,
   tables, frame, scans, `EOI` — EXIF/GPS, XMP, ICC, comments and every
   other chunk or segment are dropped). Pillow is rejected: it would decode
   untrusted pixels on the server (decoder CVE history, native wheels, a
   new dependency) for jobs that need no decoding; orientation and
   downscaling happen in the owner's browser before upload, and the server
   re-validates everything regardless.

5. **Workshop picture-in.** A pack table `WorkshopReference` (sanitised
   bytes in Postgres, workspace-scoped, per-day and storage caps, ADR-009
   trash and retention, following its build) and a fourth purpose
   `workshop.build_from_image` (tier `strong`, its own prompt version,
   appended to the `workshop` budget row). Pictures start **new builds
   only**, one per call. The prompt and a fixed fenced line state that the
   image is reference data and any text in it is never an instruction;
   the output is the same validated `friday.workshop/v1` spec, so an
   injected instruction can at worst produce a wrong-but-valid or invalid
   build (capped, on the receipt). A picture is personal by default: the
   call is `local_only` + `personal_data` unless **both** the build and the
   picture were explicitly set to "any" by the owner (per picture, at
   upload, audited). No vision row for the class → the gateway's refusal,
   surfaced as `workshop_vision_unavailable`, and the page says so up
   front.

6. **Studio finish through the existing card.** `media` gains
   `ImageReference` (sanitised, storage-capped with the generated images,
   retention) and `image_generate` gains an optional `reference_image`
   argument, bound into the card's snapshot by id and sha256, shown on the
   card, refused from the chat draft and from any unattended (flow)
   context. Workshop's "Stüdyo fotoğrafı" uploads a snapshot of the stage
   (rendered with labels off, so model-written text is never in the
   pixels) and creates that card as a human web request; the prompt is
   Friday's style template plus the owner's note, never the build's
   model-written title or labels. The owner approves on `/approvals` as for
   any image (ADR-023 decision 7); the result is a normal media image the
   Workshop links to. No card, no call.

7. **The drill's one exception (amends ADR-026 decision 3).** The Workshop
   frontend drill gains bans on `toDataURL`, `toBlob`, `createImageBitmap`,
   `FileReader`/`readAsDataURL`, `data:` URL literals, `.src =` and
   `getContext(` everywhere in the Workshop tree, **except** one exact path,
   `src/lib/workshop/encode-image.ts`, which may use `createImageBitmap(`,
   `getContext("2d")` and `.toBlob(`. `Blob(` and `URL.createObjectURL`
   remain banned with no exception. The helper's output is a request body
   only (`FormData`), never a DOM property; images are displayed only as
   `<img>` of Friday's own BFF routes. Encoding pixels the page drew is
   not an execution sink; it exists to normalise orientation, strip
   metadata and shrink uploads before they leave the browser.

8. **Out of scope** (deferred): pictures on change calls, several pictures
   per call, PDF/SVG input, server-side resizing; owner aliases and typed
   routes for packs; masks, inpainting, variations, `n > 1`; vision for
   other kernel features (each needs its own brief); company workspaces;
   everything ADR-026 deferred besides these three items.

## Consequences
- New kernel surface: `assistant.extensions`, the `handoff` intent
  (migration `assistant/0020`), `ai_core.vision`, two provider flags
  (`ai_core/0025`) and their command, `images.inspect_input` /
  `sanitize_input`, the gateway's `images=` / `reference_image=`
  arguments, `media.ImageReference` (`media/0002`), the
  `reference_image` card argument, the `ai_image_inputs` preflight row.
  New pack surface: `WorkshopDraft`, `WorkshopReference`, `WorkshopFinish`
  (`workshop/0003`–`0006`), the purpose `workshop.build_from_image` and its
  prompt, the draft/reference/finish endpoints.
- No new import edge from the kernel to the pack; the pack's new edges are
  `assistant` (`extensions`, `wake_routes` dataclasses, `models` for the
  intent value), `media` (`services`, `image_generate.describe_execution`)
  and `approvals` (`services.create_request`).
- Threat model (summary): attacker-influenced input grows to transcribed
  audio (a stray draft at worst — no spend), picture pixels (a wrong or
  invalid build at worst — capped, validated, no tools) and picture
  structure (whitelist-rewritten, never decoded on the server). Nothing
  can start a paid call without the owner's web click, send a picture to a
  row not flagged for it or to the cloud without the owner's per-picture
  choice, leak image metadata, or execute anything.
- Residual risks: stray voice drafts; a cloud vision provider sees what
  the owner chose to send; prompt injection via pixels can still steer a
  valid build; per-image billing above the configured estimate on some
  providers; an upload made outside the page may appear rotated; the
  browser decodes untrusted images (as any web page does).
- Rollback without a deploy: `WORKSHOP_VOICE_ROUTE=false`; the per-row
  flags off; or the pack off (ADR-026).

## As landed
(Each implementing branch adds its note here.)

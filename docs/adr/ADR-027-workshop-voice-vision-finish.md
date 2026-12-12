# ADR-027: Workshop Voice Drafts, Picture-In and Studio Finish (Pack Routes and Gateway Image Inputs)

## Status
Proposed 2026-12-12 — written with the Phase 7b brief
(`docs/prompts/phase-7b-workshop-followups/brief.md`) and committed with it
on `docs/p7b-brief`. Each implementing branch adds an "As landed" note to
the decision it implements. Revised the same day after the brief's
independent review (REVISE, no blocker): decision 4's JPEG/PNG grammar
(first `EOI`, one frame header, entropy data walked, unknown markers
refused, JFIF thumbnails removed), decision 3's fake-row seeding,
`routing_reason` on `NoProviderAvailable` and the per-image estimate,
decision 1's audited-command exemption, decision 2's narrower triggers,
guarded commit and labels, decision 5's model-call wording, decision 6's
`SET_NULL` job link, `read_owned_image` and orphan-free card creation,
decision 7's extra drill tokens. Becomes Accepted on the owner's review after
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
   the pack's. No new import-linter contract. Every new pack edge is pack →
   kernel (no contract restricts that direction), and the pack reads
   `media` only through `media.services` (`store_reference`,
   `read_owned_image`), never its models. The one new exemption is
   kernel-internal: the audited `set_provider_image_inputs` command imports
   `audit.services`, so the "ai_core must not import business apps"
   contract gains `ai_core.management.commands.set_provider_image_inputs
   -> audit.services` and its test's `audit.models` entry — the same
   narrow operator-command exception as `set_provider_locality`. Every kernel piece is tested in the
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
   reply or a `handoff`; declares its `handoff_pages` and
   `handoff_labels`; and is isolated (a raising handler is a miss; its
   `commit()` runs in a savepoint and a failure degrades the turn to plain
   chat with no card; a slow handler is logged — pack handlers do no
   network or model work, which the pack's drill checks statically).
   Typed turns are still never routed. A new **code-only** intent
   `handoff` (effect `proposal`; never a router result) carries a closed
   payload — route, a page the route declared, a draft UUID, one of the
   route's declared labels — sent as the `draft` event with
   `kind: "handoff"` and rendered as a card linking `page?draft=<uuid>`.
   The owner's words never travel in the payload, the event or a URL.
   Workshop registers `workshop.design` — a closed list of Turkish and
   English triggers, no model call: a leading "atölye"/"workshop" place
   word with a make verb or object word, or a design verb ("tasarla", "design a") **together with** a
   word from a closed list of Workshop objects (mechanism, gear, clock,
   box …), so "bana bir logo tasarla" stays an ordinary turn; a company
   workspace is a miss. It stores the cleaned transcript as a
   `WorkshopDraft` (24 h TTL, at most 20 live) in the route's `commit()` —
   after ADR-015's cap keeps the route — and replies with a fixed
   sentence. `/workshop?draft=<uuid>` fills the prompt box and **never
   submits**. Drafts are Friday's own short-lived proposals, not owner
   content: "dismiss" hides one, and the pack's sweep hard-deletes
   expired, used or dismissed drafts a day later — retention, not an
   ADR-009 owner delete (the words also stay in the conversation). With
   the pack off, or `WORKSHOP_VOICE_ROUTE=false`, the route does not
   exist.

3. **Gateway image inputs, per-row opt-in.** Two provider-row flags,
   `supports_vision` (chat rows) and `supports_image_reference` (image
   rows), default false, read-only in the admin, changed only by the
   audited `manage.py set_provider_image_inputs`. Only the fake rows are
   flagged, and since those rows are created by `seed_ai_defaults` (not by
   a migration), the flags are set there — in the creation defaults of
   `fake-local` / `fake-image-local` and by an update path for existing
   fake rows of those names — with the `ai_core` migration's data step
   doing the same for rows that already exist; no real row is ever
   flagged automatically. `complete(..., images=(ImageAttachment, …))` (≤ 4,
   no streaming) selects **only** vision rows — primary and fallback —
   with `personal_data` and `local_only` still applied; with none it fails
   closed (`NoProviderAvailable`, whose new `routing_reason` attribute and
   the one final row both say `vision_required`; the image filters'
   reasons take precedence over `local_only_required` /
   `personal_data_required` when several apply), never as a silent
   text-only call. `generate_image(..., reference_image=…)` does the same
   with `supports_image_reference` (`image_reference_required`).
   Metering: each image adds an **estimate** — `max(1 600, w × h / 750)`
   tokens, capped at 8 000, both bounds configurable — to the input
   estimate for reservations and budgets (ADR-023); it is an estimate, not
   a guaranteed ceiling, and the owner verifies it per provider. A
   reference row's per-image ceiling must cover its input image. Every
   attempt row and the final row record a `vision` / `reference_image`
   block (type, dimensions, size, sha256) — never bytes; actual tokens and
   cost come from the provider's usage as for any call. Adapters place
   images on the last user message (Anthropic base64 image blocks; an
   OpenAI-compatible `image_url` **data URL** — never a fetchable URL; a
   multipart `images/edits` request on the row's own host for a
   reference). No new host.

4. **Input images: PNG/JPEG, stdlib, metadata stripped, never decoded.**
   `ai_core.images.inspect_input` (PNG/JPEG only, byte, side and pixel
   caps, no APNG) and `sanitize_input`, a **whitelist rewrite over a
   closed grammar** that refuses whatever it does not name. PNG: every CRC
   checked; `IHDR PLTE tRNS gAMA cHRM sRGB IDAT IEND` kept, each at most
   once and length-checked; other ancillary chunks dropped; an unknown
   critical chunk refused; nothing after `IEND`. JPEG: the marker stream
   **and the entropy-coded data** are walked (inside a scan only `FF00`,
   `RSTn` and fill bytes); exactly one baseline/extended/progressive
   Huffman frame header (a second `SOF` is refused); the image ends at the
   **first** `EOI` and any byte after it is refused; a JFIF `APP0` is
   rewritten to its 16-byte form with no thumbnail; an `APP14` Adobe
   segment of the exact length is kept; `APP1`–`APP13`, `APP15` (EXIF/GPS,
   XMP, ICC, IPTC) and `COM` are dropped; every other marker (`DNL`,
   `DHP`, `EXP`, `DAC`, `JPGn`, arithmetic or lossless frames …) is
   refused. The existing output check `inspect` (which only checks a
   JPEG's last two bytes) is not used for inputs. Pillow is rejected: it would decode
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
   upload; audited and shown on the receipt line of every call that used
   it). A cloud vision call is a **model call** under ADR-026's
   owner-click model — the same door, budgets, caps and receipt as a text
   build — **not** an external send in ADR-004/ADR-010's sense: the image
   is the call's input to the configured model provider, not a delivery
   to a third party on the owner's behalf. No vision row for the class →
   the gateway's refusal, surfaced as `workshop_vision_unavailable`, and
   the page says so up front.

6. **Studio finish through the existing card.** `media` gains
   `ImageReference` (sanitised, storage-capped with the generated images,
   retention; the job's link to it is `SET_NULL` with the sha256 kept on
   the job, because jobs are never deleted and a protecting link would
   make every used reference permanent) and `image_generate` gains an
   optional `reference_image` argument, bound into the card's snapshot by
   id and sha256, shown on the card, refused from the chat draft and from
   any unattended (flow) context, and omitted when absent so cards made
   before the change still pass their snapshot check. `media` also offers
   `read_owned_image`, the one service through which another app (the
   Workshop's "from the media library") may read a generated image's
   bytes. Workshop's "Stüdyo fotoğrafı" uploads a snapshot of the stage
   (rendered with labels off, so model-written text is never in the
   pixels, and composited onto a solid background) and, in one
   transaction with storing the reference (so a refusal leaves no orphan),
   creates that card as a human web request; the prompt is
   Friday's style template plus the owner's note, never the build's
   model-written title or labels. The owner approves on `/approvals` as for
   any image (ADR-023 decision 7); the result is a normal media image the
   Workshop links to. No card, no call.

7. **The drill's one exception (amends ADR-026 decision 3).** The Workshop
   frontend drill gains bans on `toDataURL`, `toBlob`, `convertToBlob`,
   `createImageBitmap`, `OffscreenCanvas`, `FileReader`/`FileReaderSync`/
   `readAsDataURL`, `new Image(`, data URLs inside string literals (a
   precise regex that does not fire on a `data:` object key), `.src =` and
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

### Decision 2 — `feat/p7b-pack-routes` (2026-12-12)
- **Registration point.** `assistant/extensions.py` (`register_wake_route`,
  like `ops/extensions.py`); the kernel never names a pack. Refusals raise
  `ImproperlyConfigured`: reserved/kernel pack labels, a name outside
  `pack.<name>`, a kernel or duplicate name, an effect other than
  read/proposal, extra effects, phrases (pack routes are code-matched only),
  a non-callable handler, half-declared or malformed handoff pages/labels,
  and anything `validate_routes` refuses over kernel + registered routes.
- **Order.** `home.control` → registered pack routes (registration order) →
  `skill.*`; kernel phrase routes still match first. Voice-only, owner-only,
  ADR-015 cap unchanged.
- **Failure handling.** A raising handler is a miss (warning names the route
  and the exception class only); a slow handler logs over
  `ASSISTANT_PACK_ROUTE_SLOW_MS` (default 200). A pack result may be only
  `chat` or `handoff`, never provenance; anything else, a handoff without a
  reply or with an invalid payload, or a commit that raises (run in a
  savepoint, rolled back) degrades to a plain chat answer.
- **`handoff`.** A code-only intent (effect proposal; the classifier can't
  emit it) with the closed payload `{route, page, draft_id, label}`; the
  page and label must be ones the route declared, the id a canonical UUID.
  The chat view re-checks against the live registry
  (`extensions.registered_handoff_ok`) and emits the SSE `draft` event
  `kind:"handoff"` with exactly `page`, `draft_id`, `label` — only on the web
  channel; a node turn gets the fixed reply only. The registry lookup lives
  in `extensions`, not `services`, so `services` gains no import path to
  `wake_routes` (import-linter's proactive contract).
- **`workshop.design`.** `apps/modules/workshop/voice_route.py`, registered
  from `WorkshopConfig.ready()` iff `WORKSHOP_VOICE_ROUTE` (default on).
  Matcher: a *leading* place word ("atölyede …", "in the workshop …") with at
  least two following words, among them a make/design verb (`yap`, `çiz`,
  `kur`, `make`, `build` …) or an object word ("atölyede ne var" is a
  miss); or a design verb plus an object of the same language from a closed
  list. Three long Turkish stems (`mekanizma`, `makine`, `tutucu`) match as
  prefixes; the other stems exactly or with one closed suffix ("saati",
  "kutusu" hit; "standart", "kutup", "kasaba" miss); English words exactly
  or plural only ("party", "robotics", "standard" miss). The handler runs in
  its own savepoint. No model call, no task, no `POST calls` —
  pinned by an AST drill. Too long → fixed chat reply; 20 live drafts →
  fixed chat reply; otherwise a `WorkshopDraft` (TTL
  `WORKSHOP_DRAFT_TTL_HOURS`, default 24; cap `WORKSHOP_MAX_LIVE_DRAFTS`,
  rechecked under a row lock) and the "Atölyede aç" card.
- **Drafts.** `GET drafts`, `GET drafts/<id>` (records the first open),
  `POST drafts/<id>/dismiss`; missing/expired/used/dismissed/foreign → plain
  404. `POST calls` takes an optional `draft` (claimed at most once inside the
  call's transaction; a non-live draft → `invalid`). `sweep_calls` also
  hard-deletes drafts one day after they stop being live. Audits carry the
  id, source and length — never the text.
- **Frontend.** `HandoffCard` re-validates (page pattern *and* a nav href,
  UUID id, label length) or renders nothing; `/workshop?draft=<uuid>` fetches
  the draft once and makes its text the prompt box's controlled value (mode
  "Yeni yapı", focused, "Sesli taslak — göndermeden önce kontrol et"); nothing
  is sent until "Gönder", which names the draft. A "Sesli taslaklar" strip
  lists live drafts (open / dismiss).

### Decisions 3 and 4 — `feat/p7b-vision-gateway` (2026-12-12; note written at closeout)
Branch 2 (`01eac651`, merge `43b42915`) did not add its own note; this one
is written from its commit and code at the Phase 7b closeout.
- **Flags.** `ModelProvider.supports_vision` / `supports_image_reference`
  (default false; `ai_core` migration `0025` adds them and flags only the
  existing FAKE rows of the matching capability). Read-only in the admin;
  changed only by the audited `manage.py set_provider_image_inputs <row>
  --vision on|off` / `--reference on|off` (audit
  `ai_core.provider_image_inputs_changed`; a flag on the wrong capability
  is refused and audited). `seed_ai_defaults` flags new and existing fake
  rows only, never a real row, even one named like a fake.
- **Gateway.** `complete(..., images=...)` selects only vision rows
  (primary and fallbacks; `local_only` / `personal_data` still applied),
  refuses streaming and more than `AI_VISION_MAX_IMAGES` before any row,
  reserves the per-image estimate `min(AI_VISION_TOKENS_PER_IMAGE_MAX,
  max(AI_VISION_TOKENS_PER_IMAGE, ceil(w × h / 750)))` and records
  `context_report["vision"]` (type, dimensions, size, sha256) on every
  attempt and the final row. `generate_image(..., reference_image=...)`
  does the same with `supports_image_reference` and
  `context_report["reference_image"]`. With no eligible row:
  `NoProviderAvailable.routing_reason` `vision_required` /
  `image_reference_required` (pinned order: `all_cooling` → the image
  reasons → `local_only_required` → `personal_data_required`).
- **`ai_core.vision`.** `ImageAttachment` (the bytes never in a `repr`),
  `attachment_from_bytes` (runs `inspect_input`: a picture with metadata
  left is refused — callers sanitise first; the gateway never mutates
  bytes), `recheck` and the estimate.
- **Adapters.** Images go on the last user message before its text
  (Anthropic base64 image blocks; OpenAI-compatible `image_url` data URLs).
  The OpenAI-compatible reference path posts multipart to `images/edits`
  or the row's `IMAGE_EDIT_ENDPOINT_PATHS` path on the row's own
  `base_url`; a path naming a host, a parent step, a query (and, since the
  closeout, a fragment, a backslash, `//` or any percent-encoding) is
  refused with no request, and the boot check refuses the same values.
  The fake's colour follows the reference's sha256 (so a test sees that
  the reference arrived).
- **Decision 4 grammar** (`ai_core.images.sanitize_input` /
  `inspect_input`): as decided — the PNG chunk whitelist with length and
  once-only checks, unknown critical chunks and bytes after `IEND`
  refused; the JPEG walked through the entropy data to the **first**
  `EOI`, one `SOF0/1/2` only, the closed marker list, JFIF `APP0`
  rewritten to 16 bytes, Adobe `APP14` kept, metadata dropped. Since the
  closeout an `SOS` must name at most the frame's component count, each a
  distinct component the frame declared, and a frame repeating a
  component id is refused. Fixtures: two JPEGs made on this machine with
  macOS ImageIO (`ai_core/tests/fixtures/vision_*.jpg`; no download).
- **Preflight.** Kernel row `ai_image_inputs` (which rows are flagged;
  WARN for a metered vision row without a price or ceiling). Settings
  `AI_VISION_*` and `IMAGE_EDIT_ENDPOINT_PATHS` are boot-validated.

### Decisions 5 and 7 — `feat/p7b-workshop-picture-in` (2026-12-12)
- **Pictures.** `WorkshopReference` (pack table, migration 0004): sanitised
  bytes (`ai_core.images.sanitize_input` — PNG/JPEG re-written, metadata
  gone), type, size, dimensions, sha-256, `source` (`upload`; `media` is
  branch 5), `provider_class` (default `local`), the build it started, and
  ADR-009 `deleted_at`. `POST references` is multipart only (JSON → 415),
  guarded by a Content-Length check and a streamed `MaxSizeUploadHandler`
  at `AI_VISION_MAX_BYTES` + 64 KiB (413 `workshop_reference_too_large`);
  daily cap `WORKSHOP_REFERENCES_PER_DAY` (429), workspace storage cap
  `WORKSHOP_REFERENCE_STORAGE_MAX_MB` counted over live *and* trashed rows
  (409 `workshop_reference_storage_full`), both checked under a workspace
  row lock. Lists never carry bytes. `GET references/<id>/image`
  re-inspects the stored bytes before serving them (`nosniff`,
  `default-src 'none'; sandbox`, `private, no-store`).
- **Lifecycle.** An unattached picture moves to the trash after
  `WORKSHOP_REFERENCE_UNATTACHED_HOURS` (counted from `updated_at`, so a
  restore gives a fresh window) and is purged with the trash retention. An
  attached picture follows its build: trashed, restored and purged with it
  (the build's own trash stamp marks which pictures it took along). A
  picture an in-flight call uses cannot be trashed (`workshop_busy`); one
  whose build is in the trash cannot be restored alone.
- **Build from a picture.** `POST calls` takes an optional `reference`, for
  `mode: "new"` only; it is claimed under a row lock (foreign, trashed or
  already attached → `invalid`) and the call records `reference`,
  `reference_sha256` and `reference_cloud_allowed` (kept on the call so the
  receipt survives a purge). The run uses `workshop.build_from_image`
  (tier strong, budget `workshop`, prompt
  `friday_workshop_build_from_image` v1 from migration 0005) with exactly
  one image through the gateway (`images=`); local-only unless the build is
  cloud-allowed *and* the picture's own opt-in is on. The prompt adds a
  fixed `<reference_image>` line; the image is reference data and text in
  it is never an instruction. A picture changed or gone between request and
  run → `workshop_reference_invalid`; no eligible vision provider →
  `workshop_vision_unavailable`; unattended runs stay denied. `GET status`
  reports `vision {local, any}` and the picture caps. The receipt marks
  "görselden" / "görsel: bulut izinli"; `workshop.call_finished` audits
  carry the sha-256 only.
- **Preflight.** `workshop_sanitizer` (PNG `tEXt` and JPEG Exif self-tests
  must come out clean), `workshop_vision_usage` (no vision row on a provider
  without `supports_vision`, no reference image on one without
  `supports_image_reference`), the budget/prompt rows for the new purpose,
  and a vision note (WARN when pictures exist but no vision row does).
- **Frontend.** `ReferencePicker` ("Görsel ekle", PNG/JPEG/WebP; "Bu görsel
  bulut modeline gidebilir", off by default; disabled with a reason when
  `status.vision` has no row) re-encodes through
  `src/lib/workshop/encode-image.ts` (upright, long side ≤ 2048, JPEG 0.9 /
  PNG) and posts `FormData` to the BFF, which counts the streamed bytes with
  the backend's cap and serves the image only when its declared type and
  signature agree. A picture locks the mode to "Yeni yapı". The thumbnail is
  an `<img>` of the BFF image route. "Görseli çıkar" trashes the unused
  upload (it still counts toward the caps until purged, as D8 says). A
  picture belongs to the build its call started even when that call fails,
  so a retry from a picture needs a fresh upload (runbook §6.1). The
  receipt's "görsel: bulut izinli" is recorded only when both the build and
  the picture allow the cloud — the same rule the run uses. The encoder
  flattens every picture onto white and redoes a PNG over 4 MiB as JPEG.
- **Drill.** The decision-7 patterns are banned across the Workshop tree;
  `encode-image.ts` alone may use `createImageBitmap(`, `getContext("2d")`
  and `.toBlob(` (cut by exact path before the scan; its mocking test is
  excluded by exact path); it is imported by name, only by
  `ReferencePicker.tsx`, and its blob only reaches `FormData.append`. One
  addition the brief did not list: `WorkshopStage.tsx`'s Phase 7 WebGL probe
  keeps `getContext("webgl2")` / `getContext("webgl")` by the same exact-path
  cut (a capability check that reads no pixels); every other `getContext(`
  there still fails the drill.

### Decision 6 (media part) — `feat/p7b-media-reference` (2026-12-12)
- **Model.** `media.ImageReference` (`media/0002_imagereference`):
  workspace-scoped, `created_by`, sanitised bytes in a `BinaryField`, type,
  dimensions, size, sha256, closed `source` (`workshop`), `deleted_at`.
  `ImageJob.reference` is `SET_NULL`; `ImageJob.reference_sha256` is copied
  from the card's snapshot and survives the purge.
- **Services.** `store_reference(*, workspace, actor, data, source)`: owner,
  personal workspace, never unattended; `sanitize_input`; counted with the
  generated images against `IMAGE_STORAGE_MAX_MB` (per-workspace row lock;
  `MediaStorageFull`, nothing deleted); audited `media.reference_stored`.
  `read_owned_image(*, actor, workspace, image_id)`: a live generated image
  the actor owns in a personal workspace, re-`inspect`ed, else `None`; not
  audited.
- **The card.** Optional `reference_image` (UUID); `clean_arguments` omits
  it when absent (an older pending card cleans to its stored arguments and
  still approves — tested with a fixture in the old payload shape). The
  payload gains `reference_sha256` only with a reference. Refusals before a
  card: `reference_unavailable` (missing, trashed, foreign),
  `reference_not_allowed` (any unattended context, checked in both
  `precheck_request` and `prepare_payload`), `no_provider` (no
  `supports_image_reference` candidate for the class). At approval and at
  claim the reference must be live with the bound sha256, and the bytes are
  re-checked through `vision.attachment_from_bytes` with their sha256
  compared — else the job ends `snapshot_changed`. `ImageDraftArgs` is
  unchanged (so flow fingerprints do not drift). Audit rows carry
  `reference_sha256` (`""` without one).
- **Retention.** The daily `media.tasks.retention` also trashes references
  older than `IMAGE_REFERENCE_RETENTION_DAYS` (30, 1–365) that no pending
  card names and no pending/running job holds, and purges them
  `TRASH_RETENTION_DAYS` after the trash move (`media.reference_expired`,
  `media.reference_purged`); the pending-card lookup reaches the approval
  model through `ImageJob`'s string FK, so `media` still never imports
  `approvals`.
- **API / frontend.** `GET /api/v1/media/references/<id>` (owner web; live
  only; re-checked by `inspect_input`; image headers; company workspace →
  403 `personal_only`). BFF `GET /api/media/references/[referenceId]`
  (PNG/JPEG only, ≤ 5 MiB, signature must match) through a shared
  `lib/image-passthrough.ts`; the card shows "Referans görsel" as an `<img>`
  of that route, or a notice when the reference is gone.

### Decisions 6 and 7 (Workshop part) — `feat/p7b-studio-finish` (2026-12-12)
- **Model.** `WorkshopFinish` (pack migration `0006_workshopfinish`, after
  `media/0002`): workspace-scoped; `build` and `version` CASCADE (a finish
  goes with its build's purge); `style` (`studio` | `miniature`), `size`,
  `provider_class`; `approval_request` and `reference` are string FKs,
  `SET_NULL`, with `reference_sha256` kept on the row. The card's and the
  job's state are never copied: `GET builds/<id>/finishes` reads them live
  (`pending`, `approved`, `running`, `done` + media `image_id`, `failed` +
  outcome, `rejected`, `expired` — a pending card past its TTL counts as
  expired — or `gone`).
- **Request** (`finish.request_finish`, `POST builds/<id>/versions/<n>/finish`,
  multipart, the `POST references` size guard): owner + web + personal +
  never unattended (`services.require_owner`; the view also carries
  `IsWebChannel` + `IsOwner` + `for_actor`, because `store_reference` takes
  no channel); a live build and one of its versions (any version); the
  fields (closed style; note ≤ `WORKSHOP_FINISH_NOTE_MAX_CHARS`, 0–1000,
  default 300, `image_generate`'s prompt rules; `IMAGE_SIZES`; class
  `local` default); one finish in progress per build →
  409 `workshop_finish_pending` (pending card, or an approved card whose job
  has not finished); then the provider probe
  (`has_eligible_provider(capability=image, reference=True)`) → 409
  `workshop_finish_unavailable` with nothing stored; then ONE transaction:
  build row lock + pending re-check, `store_reference(source="workshop")`,
  `create_request(image_generate, origin="human", channel=web)`, the row,
  audit `workshop.finish_requested` (style, size, class, card id, reference
  sha256, note length — never the note). A refusal inside it rolls the
  reference back: media's `no_provider` → `workshop_finish_unavailable`;
  `storage_full`, `daily_limit` and any other card refusal → 400 `invalid`
  with the closed code as `reason` (the generic validation case is
  `card_refused`); a refused snapshot → `workshop_reference_invalid`.
  `image_generate.precheck_request` therefore runs inside the caller's
  transaction on this path (it only reads rows; no model call).
- **Prompt.** Friday's template per style ("Ekteki 3B modelin, nötr gri
  fonda, yumuşak stüdyo ışığında çekilmiş gerçekçi bir ürün fotoğrafı." /
  the miniature variant) plus the owner's note — never the build's title or
  labels (tested with canary title/label fixtures).
- **From the media library.** `POST references/from-media {image_id,
  provider_class?}` → `references.add_from_media`: bytes only through
  `media.services.read_owned_image`, re-sanitised (WebP → 400
  `workshop_reference_invalid`, reason `unknown_type`), the same daily and
  storage caps as an upload, `source=media`, audit `workshop.reference_added`
  with `media_image_id`; anything the owner may not read is a 404.
- **Status, receipt, preflight.** `GET status` gains `finish {local, any,
  styles, sizes, default_size, note_max_chars, background}`; the receipt
  gains `finishes` (each card's job cost, `budget: "image"`) and
  `finishes_total_usd`, outside the Workshop's own `total_usd`;
  `workshop_pack` notes `finish: local yes|no, any yes|no` (detail only).
- **Frontend.** `FinishPanel.tsx` (style, note, size, "Bulut modeli
  kullanılabilir"; the button is the only trigger; the list links pending
  cards to `/approvals` and shows a done photograph as an `<img>` of
  `/api/media/images/<id>`). `StageGL` fills a `snapshotRef` with
  `snapshot(background)`: `takeSnapshot` hides the label overlay, renders one
  1024 × 1024 frame at pixel ratio 1, calls `encodeCanvas(gl.domElement,
  {type: "image/png", background})` once in the same task, and restores
  size, ratio, camera aspect and labels. The background is the grey the
  template names (`#8a8f98`, sent by the status block). `ReferencePicker`
  gains "Görseller'den seç" (lists `/api/media/images`; WebP disabled). BFF:
  `builds/[buildId]/versions/[number]/finish` (the picture upload's streamed
  cap), `builds/[buildId]/finishes`, `references/from-media`.
- **Drill.** The encoder's importers are now exactly `ReferencePicker.tsx`
  (`encodeImage`) and `stage/StageGL.tsx` (`encodeCanvas`, one call, PNG with
  the background); `FinishPanel.tsx` does not import it and its snapshot
  blob only reaches `form.append("snapshot", …)`. The `StageSnapshot` type
  lives in `lib/workshop/types.ts` so no module but `WorkshopStage`'s
  dynamic import reaches `StageGL` (the hud-scan rule).
- **Media.** One comment only in `store_reference`: its storage cap is soft
  (a finishing image job does not take the workspace lock).

## Closeout (`chore/p7b-closeout`, 2026-12-13)
Status stays **Proposed** until the owner's review (runbook §12.4 step 1).
- **E2e.** `backend/apps/modules/workshop/tests/test_workshop_7b_e2e.py`
  (mocked gateway adapter and the fake image row only; the `connect` guard
  on; on-commit dispatch executed, Celery eager): a node voice turn "Friday,
  bana bir saat mekanizması tasarla" → one draft, zero `ModelUsage` and
  `WorkshopCall` rows → the owner opens it (still zero) → sends it (build
  v1, the draft used) → uploads a PNG with a `tEXt` chunk and a JPEG with
  GPS EXIF (both stored and served without them) → builds from the PNG (v1
  of a second build, one `workshop.build_from_image` row with a `vision`
  block) → studio finish (one pending human/web `image_generate` card, no
  `ModelUsage`) → approve over `/api/v1/approvals` → media's job runs once
  with the snapshot as its reference; the image is listed `done` in
  `finishes`, on the receipt and served by media.
  `frontend/e2e/workshop-7b.e2e.ts` (Playwright) drives the same story in
  the browser (a web voice turn through the chat endpoint with
  `input_mode: "voice"`, the draft strip, "Görsel ekle", "Stüdyo fotoğrafı
  iste", "Onayla" on `/approvals`) against an isolated backend with the
  fake provider; Chromium runs WebGL on SwiftShader.
- **Found by the browser e2e (fixed here).** (a) DRF answered **406** to
  the BFF's `Accept: image/png, image/jpeg[, image/webp]` on every
  picture-bytes route — media's generated image and reference, the
  browser capture and the Workshop reference image — so the page's
  `<img>` never loaded; `core.negotiation.BinaryContentNegotiation` keeps
  the default choice when one matches and otherwise answers with the JSON
  renderer (bytes unchanged, errors still JSON). (b) "Stüdyo fotoğrafı
  iste" could be enabled before the Canvas had mounted its scene (lazy
  module, measured size), and a replaced scene's late cleanup could clear
  the new scene's snapshot; the stage now reports `onSnapshotReady`,
  clears only its own snapshot, and the button waits for it.
- **Review follow-ups (branches 1–5).** Voice route: "parça" takes no
  "-lı/-li/-lu/-lü" adjective suffix ("bana bir parçalı grafik tasarla" is
  a miss; vectors added, hits kept). Decision 4: the `SOS` component check
  above. Decision 3: the edit-path refusals above (adapter and boot
  check). Media: `expire_references` re-checks the in-use state inside
  each row's transaction, under the row lock. Studio finish: a succeeded
  job whose image was purged is `image_gone` (not `failed`); an approved
  card with no job past `WORKSHOP_CALL_TIMEOUT_S` is `stale` and no longer
  blocks a new finish; the list, receipt and in-progress check read jobs
  and images in two queries (`media.image_generate.describe_executions`; a
  query-count test). Frontend: the media chooser's key is in the central
  `queryKeys`; labels for the two new states; a test that a rejected encode
  restores size, pixel ratio, aspect and labels.
- **Not changed.** Decisions 1, 2, 5, 6, 7 and 8 stand as landed. No new
  dependency, host, port, secret or download.

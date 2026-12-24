# Phase 7b — Workshop follow-ups (brief)

**Status: Complete 2026-12-13** (`chore/p7b-closeout`, on `integ/phase-13`
after `feat/p7b-pack-routes`, `feat/p7b-vision-gateway`,
`feat/p7b-media-reference`, `feat/p7b-workshop-picture-in` and
`feat/p7b-studio-finish`). Runbook: `docs/runbooks/workshop.md` §12;
ADR-027 stays **Proposed** ("As landed" notes and "Closeout"). **Owner
steps remain** (below, and runbook §12.4): review ADR-027; the first voice
draft; choose a vision row; the first picture build and the first studio
finish (both cost money); a reference-image row; the two-week go/no-go.
The original status line follows.

Status: written 2026-12-12 after Phase 7 closed on `integ/phase-13` (tip
`68176bc0`, "Merge fix/p7-compose-wiring into integ/phase-13";
`docs/research/2026-12-friday-v2-plan.md` §G). The owner chose **Phase 7b —
Workshop follow-ups**: the three items Phase 7 deferred to 7b by name
(`docs/prompts/phase-7-workshop/brief.md` "Deferred (Phase 7b or later)"):
the **voice route**, **picture / floor-plan in (vision)** and the
**studio-photo finish**. Hand tracking, print-service sends and the rest of
that list stay deferred (below). Integration branch: `integ/phase-13`. Not
started; every branch below is reviewed by an independent Claude Code
subagent on Sonnet 5 (APPROVE) before it merges. Everything stays on this
machine (127.0.0.1): no new host, published port, sidecar, secret, model or
binary download, and **no new Python or npm dependency** (Pillow is
considered and rejected, D7). **ADR-027** (Proposed) is written with this
brief and lands with this docs change (`docs/p7b-brief`); each implementing
branch adds an "As landed" note to the decision it implements. ADR-026 stays
as it is, except that ADR-027 decision 7 amends its decision 3 (the
frontend drill gains exactly one exact-path exception; D12 below).
Revised 2026-12-12 after an independent Sonnet 5 review (REVISE: no
blocker, 5 major, 10 minor, 8 nits; each finding re-checked against the
code): the JPEG/PNG input rewrite walks to the **first** EOI and refuses
duplicate frames, unknown markers and trailing bytes (D7; today's
`images._jpeg` checks only the last two bytes); the fake rows are flagged
in `seed_ai_defaults` (D5/D6); `ImageJob.reference` is `SET_NULL` (D10);
the audited command's `ignore_imports` entries (D5, branch 2); "from
media" moved to branch 5 through a new `media.services.read_owned_image`
(D8, D10); narrower voice triggers, a guarded pack `commit()`,
`handoff_labels`, `kind: "handoff"`, `routing_reason` on
`NoProviderAvailable`, the per-image token estimate, the snapshot
argument rule for old cards, orphan references, streamed uploads, the
cloud-vision wording, the `0005` dependency and the drill tokens.

## Goal
1. **"Friday, bana bir saat mekanizması tasarla"** spoken to the web voice
   view or to a Friday node → Friday answers with a fixed sentence and a
   **proposal**: a Workshop draft holding the words, and in the
   conversation a card "Atölyede aç". Opening it shows `/workshop` with the
   text in the prompt box. **Nothing is sent**: a build costs money, so only
   the owner's own click on "Gönder" starts a call (Phase 7 D6 unchanged).
   The route is contributed by the pack through a new **kernel
   registration point**; with the pack off the route does not exist.
2. **Picture in.** The owner attaches a picture (a sketch, a photo of an
   object, a floor plan) on `/workshop` and asks for a build from it. The
   picture reaches a **vision-capable** provider row through the
   InferenceGateway (a new, explicit image-input path with its own
   capability flag, metering and `ModelUsage` record); text inside the
   picture is data, never an instruction; the picture's metadata is
   stripped on the server; nothing is decoded on the server.
3. **Studio-photo finish.** On any version, "Stüdyo fotoğrafı" takes a
   snapshot of the stage, stores it as a reference image and proposes
   ADR-023's gated `image_generate` card with that reference; after the
   owner approves the card on `/approvals`, the generated photograph lands
   in the media library and is shown in the Workshop.

**Nothing widens a rule:** the voice route only proposes (ADR-015); every
model and image call goes through the gateway with a purpose and a
`ModelUsage` row; an image goes only to a row flagged for it; only the
owner's web click spends; `image_generate` keeps its card (ADR-023
decision 7); every new table is workspace-scoped behind `for_actor()`;
deletes are trash moves (ADR-009); the kernel still never imports the pack.

## Non-goals
- **No auto-submit, ever.** The voice route never creates a `WorkshopCall`
  and never calls the gateway. A typed chat turn is never routed (today's
  rule, `assistant/wake_routes.py:7-8`).
- No model-written code, no iframe, no CSP change (ADR-026 decision 3
  stands). No server-side image decoding, resizing or re-encoding (no
  Pillow, no native codec, D7).
- No picture on a **change** call (7b: pictures start a new build only);
  no more than one picture per build call; no video, no PDF, no SVG.
- No image editing beyond "one reference image → one generated image"
  (inpainting, masks, variations and `n > 1` stay deferred, Phase 19 brief
  `docs/prompts/phase-19-providers-media/brief.md:1017-1019`).
- No streaming completion with images (`stream=True` + images is refused).
- No owner aliases for pack routes, no typed-chat route, no new channel,
  no node change (a node speaks the fixed reply like any route reply).
- No company workspaces, no sharing, no hand tracking, no print-service
  sends, no GLB export, no second module pack (Deferred).
- No change to `image_generate`'s chat draft (`ImageDraftArgs`, never a
  reference) or to who may propose a card (`request_origins`).

## Baseline (verified against the code, 2026-12-12, tip `68176bc0`)

### The pack and its contracts
- `backend/apps/modules/workshop/` exists (Phase 7): `apps.py` (`ready()`
  registers the preflight row through `ops.extensions`),
  `builder.py` (purposes `workshop.classify|build|change` at
  `builder.py:74-81`, the pack's own fence `_fence` at `:191`,
  `build_messages` at `:204`, `request_call` at `:431`, `run_call` at
  `:621`), `models.py`, `services.py`, `views*.py`, `tasks.py`,
  `preflight.py`, migrations `0001_initial`, `0002_prompts_and_budget`.
- `backend/pyproject.toml:184-193`: kernel → `apps.modules` forbidden (no
  `ignore_imports`), `apps.modules` → `config` forbidden. No contract
  restricts a pack importing a kernel app. The media contracts
  (`pyproject.toml:1129`, `:1145`) list kernel source modules only, so the
  pack may import `media`; `media` may import only core, workspaces,
  audit, ai_core and `tools.registry`.
- `ops/extensions.py` is the one kernel registration point (preflight
  checks only): a module-level registry, `register_preflight(name, fn)`,
  filled from a pack's `AppConfig.ready()`.
- `WORKSHOP_ENABLED` appends the app in `config/settings/base.py:147-149`;
  `workshop.*` tiers at `base.py:737-739`.

### Voice routing
- `assistant/wake_routes.py`: the route table `ROUTES` (phrase routes),
  `tool.*` routes, `CODE_ROUTES` (`home.control`, `:333`),
  `validate_routes` (`:359`, run once from `AssistantConfig.ready`,
  `assistant/apps.py:27-30`), `route_voice_turn` (`:663`; returns None
  unless `input_mode == voice`, `:672`; phrase → `tool.*` aliases →
  `CODE_ROUTES` (`:692`) → `skill.*` aliases (`:696`)), `_finish` (`:700`;
  the ADR-015 cap and the effect check).
- A route's result is a `RouteResult(intent, intent_payload, reply_text,
  commit)`; effects are `read` or `proposal` (`home.control` alone may add
  `direct_home`, ADR-018). `commit()` runs only after the cap keeps the
  route.
- `Message.Intent` (`assistant/models.py:117-134`) is closed; code-only
  intents are listed in `assistant/intent.py:45` (`CODE_ONLY_INTENTS =
  {HOME_DIRECT}`, never a router result); `INTENT_EFFECTS` and
  `VOICE_ALLOWED_EFFECTS` at `assistant/services.py:1004-1028`.
- The chat view calls `route_voice_turn` for every turn
  (`assistant/views.py:375`); a `node_voice` turn is forced to
  `input_mode=voice` (`:340-341`); a routed reply is streamed with no
  gateway call (`static_reply_stream`); cards reach the client as the
  `draft` SSE event (`assistant/views.py:618-650`), discriminated by
  `kind` (`task`, `intent`, `tool`), parsed by `frontend/src/lib/sse.ts`
  (typed in `frontend/src/types/api.ts`) and rendered by
  `frontend/src/components/chat/ChatView.tsx` (and the voice view through
  `frontend/src/lib/voice/`).
- `_finish` calls a route's `commit()` unguarded (`wake_routes.py:725`).
  `WakeTurn` (`:111-126`) carries no message id (the user message row is
  saved after routing).
- The pack's `workshop.tasks.sweep_calls` runs every 60 s
  (`config/celery.py:344-347`, beat entry `workshop-sweep-calls`, mounted
  only when the pack is installed).
- There is **no** extension point for routes: Phase 7 deferred the voice
  route for exactly this reason (Phase 7 brief, Deferred).

### Gateway and images
- `InferenceGateway.complete(purpose, messages, *, …)`
  (`ai_core/gateway.py:343`) takes text messages only; adapters pass
  `messages` through (`ai_core/adapters/anthropic.py:44-65`,
  `openai_compat.py:199-210`); `BaseAdapter.complete(messages, params, *,
  purpose)` (`adapters/base.py:220`). Input tokens are estimated from
  `content` strings (`ai_core/metering.py:181`). There is **no image
  input path** anywhere (ADR-023 and the Phase 19 brief deferred vision,
  `phase-19-providers-media/brief.md:1018-1019`; `media/image_generate.py:46`
  "never a model (there is no vision path)").
- `ModelProvider.Capability` is `chat|embedding|stt|tts|image`
  (`ai_core/models.py:39-44`); there is no per-row flag for image input.
  Selection: `_eligible_providers(capability, personal_data)`
  (`gateway.py:1270`), `_select_providers(...)` (`:1353`),
  `has_eligible_provider(purpose, personal_data, capability, local_only)`
  (`:1000`).
- `generate_image(purpose, prompt, *, params, …)` (`gateway.py:687`) is
  text-to-image only; the OpenAI-compatible adapter posts JSON to
  `images/generations` (or `IMAGE_ENDPOINT_PATHS[row]`,
  `openai_compat.py:405-470`) and refuses URL-only answers; every output is
  checked by `ai_core.images.inspect` (`ai_core/images.py:90`: PNG/JPEG/WebP
  by signature, truncation, `IMAGE_MIN_SIDE`..`IMAGE_MAX_SIDE`),
  **standard library only** (`images.py:1-2`, "no Pillow, no new
  dependency"). `images.make_png` builds test PNGs. The PNG walk
  (`_png`, `:114`) checks every CRC and refuses bytes after `IEND`; the
  JPEG walk (`_jpeg`, `:154`) is **weaker**: it only requires the last two
  bytes to be `FFD9`, stops at the first `SOS` (never walks the
  entropy-coded data, so bytes after an earlier `EOI` pass), and keeps the
  last `SOFn` it saw (a second frame header is not refused). Good enough
  for provider output it never forwards; not for input Friday forwards
  (D7).
- `backend/pyproject.toml` dependencies: no Pillow, no image library.
- The FakeAdapter answers per purpose (`ai_core/adapters/fake.py:455-461`,
  hand-written `workshop.*` literals) and generates images
  (`fake.py:513`). The fake rows `fake-local` (chat) and
  `fake-image-local` (image) are created by `seed_ai_defaults` with
  `get_or_create` (`ai_core/management/commands/seed_ai_defaults.py:1116-1129`,
  `:1815-1825`; "flags and prices are set on creation only"), not by a
  migration.
- Audited operator commands in `ai_core` (`set_provider_personal_data`,
  `set_provider_locality`, `set_provider_key_pool`) import
  `audit.services` through named `ignore_imports` entries of the
  "ai_core must not import business apps" contract
  (`backend/pyproject.toml:232-256`), each with its test's `audit.models`
  entry.
- `NoProviderAvailable()` (`ai_core/exceptions.py:37`) carries no reason;
  the reason is only on the final row (`_no_provider_error`,
  `gateway.py:1907-1929`: `all_cooling`, then `local_only_required`, then
  `personal_data_required`).
- Uploads: `voice/views.py:128-141` checks `Content-Length` first, then
  streams through `core.uploads.MaxSizeUploadHandler` before parsing
  (413 above the cap); its cap sits below Django's 2.5 MB in-memory
  threshold.

### Media and the card flow
- `media` (Phase 19 D7, ADR-023 decision 7): `ImageJob` (one approved
  card's run, at most once) and `GeneratedImage` (bytes in a
  `BinaryField`, `kept`, `deleted_at`, retention) in `media/models.py`;
  the gated tool `image_generate` (`media/image_generate.py`): arguments
  `prompt|size|provider_class` only (`clean_arguments`, `:208`),
  `ImageDraftArgs` for the chat router (`:151`), `request_origins =
  {human, flow}`, `request_channels = {web, system}` (`:620-621`), the
  job's `run()` (`:424`) calls `generate_image` with `personal_data` and
  `local_only` for a `local` card. `GeneratedImage.job` is `PROTECT` and
  `ImageJob` rows are never deleted (`media/models.py`), so anything an
  `ImageJob` protects is kept forever. There is no service that returns a
  generated image's bytes to another app: only `media/views.py::_image`
  (`:180`) reads them, for the HTTP view.
- A pending card's snapshot is re-checked by `snapshot_refusal`
  (`media/image_generate.py:343`): `clean_arguments(arguments) !=
  arguments` → `snapshot_changed`.
- Cards are created through `approvals.services.create_request(*,
  workspace, actor, tool_name, payload, origin, channel)`
  (`approvals/services.py:324`); the `/media` form posts to
  `/api/approvals/requests` with `origin=human` (`frontend/src/lib/api/media.ts:46`).
- Image bytes are served by `ImageDetailView` (`media/views.py:189-212`):
  re-inspected before serving, `nosniff`, `Content-Security-Policy:
  default-src 'none'; sandbox`, `Cache-Control: private, no-store`.

### Frontend
- The Workshop frontend drill (`frontend/src/components/workshop/drill.test.tsx:28-44`)
  bans, with **no allowlist**, `eval(`, `new Function`, `Function(`,
  string timers, non-literal `import(`, `new Worker`, `Blob(`,
  `URL.createObjectURL`, `innerHTML`/`outerHTML`/`insertAdjacentHTML`,
  `document.write`, `dangerouslySetInnerHTML`, `srcdoc`, `<iframe` across
  `app/(shell)/workshop`, `components/workshop`, `lib/workshop`,
  `app/api/workshop`.
- The stage is an R3F `Canvas` with `frameloop="demand"` and
  `gl={{ antialias: true, alpha: true, powerPreference: "default" }}`
  (`components/workshop/stage/StageGL.tsx:67-71`): no
  `preserveDrawingBuffer`. Labels are an HTML overlay, not canvas pixels.
- Multipart uploads already pass through BFF routes
  (`src/app/api/knowledge/documents/file-upload/route.ts`,
  `src/app/api/voice/transcriptions/route.ts`); the backend precedent is
  `voice/views.py:128` (`MultiPartParser`).

## Decisions

### D1 — What lives where (ADR-027 decision 1)
| Piece | Home | Why |
|---|---|---|
| Route registration point, `handoff` intent, its card | kernel `assistant` (+ chat/voice frontend) | the route table and the chat turn are kernel; the pack registers, the kernel never looks the pack up |
| The `workshop.design` route, drafts | pack | Workshop text and tables stay in the pack |
| Image inputs to `complete()` (vision) and to `generate_image()` (reference) | kernel `ai_core` | ADR-003: one door; every provider call and its metering is ai_core's |
| Input image sanitising (`sanitize_input`) | kernel `ai_core.images` (stdlib) | next to the existing output checks; reused by media and the pack |
| Reference images for `image_generate`; `read_owned_image` (a generated image's bytes for another app) | kernel `media` | the card, the job and the gateway call are media's; the pack cannot extend a kernel tool or read media's tables |
| Workshop references, `workshop.build_from_image`, the finish, "from the media library" | pack | |

No new import-linter **contract**. One pair of new `ignore_imports`
entries, in the existing "ai_core must not import business apps" contract
and owned by branch 2 (which therefore also edits `backend/pyproject.toml`):
`ai_core.management.commands.set_provider_image_inputs -> audit.services`
and its test's `ai_core.tests.test_image_inputs -> audit.models` — the
same narrow operator-command exception as `set_provider_locality`
(`pyproject.toml:242-246`). The pack's new edges are `assistant.extensions`,
`assistant.wake_routes` (the dataclasses), `assistant.models` (the intent
value), `ai_core`, `media.services`, `media.image_generate`
(`describe_execution`) and `approvals.services` — all pack → kernel, which
no contract restricts. The pack never queries a `media` model directly.
The kernel-only CI job (Phase 7 D1, `rm -rf backend/apps`) must stay green
on every branch: the registries are empty and every kernel feature here
(handoff intent, image inputs, media references) works and is tested
without the pack.

### D2 — Pack-contributed wake routes: `assistant/extensions.py` (branch 1; ADR-027 decision 2)
- New kernel module `assistant/extensions.py`, mirroring `ops/extensions.py`:
  `register_wake_route(route: WakeRoute, *, pack: str)`,
  `unregister_wake_route(name)` (tests), `registered_wake_routes()` (in
  registration order). `assistant` never imports a pack.
- **Registration rules** (checked in `register_wake_route`, `ImproperlyConfigured`
  otherwise, so a bad pack refuses to boot): `pack` is a lowercase app
  label; `route.name` starts with `f"{pack}."` and matches `_ROUTE_NAME`;
  not a name of any kernel route (`ROUTES`, `CODE_ROUTES`, `tool.*`,
  `skill.*`) or an already registered one; `effect` is `read` or
  `proposal`; **`extra_effects` is empty** (only `home.control` may ever
  declare `direct_home`, ADR-018); `matched_by_code=True` and no
  `default_phrases` (a pack route is a code matcher, so it can never clash
  with or shadow a kernel phrase); `handoff_pages` (new optional
  `WakeRoute` field, default `()`) is a tuple of shell paths matching
  `^/[a-z][a-z0-9-]{0,31}$`; `handoff_labels` (new optional `WakeRoute`
  field, default `()`) is a tuple of Friday-authored labels, each 1..40
  characters, no control or format characters; a route that declares one
  of the two must declare both. Kernel routes keep both empty. Then
  `validate_routes` is re-run over the kernel table plus every registered
  route.
- **Order in `route_voice_turn`:** phrase routes → `tool.*` aliases →
  `CODE_ROUTES` (`home.control`) → **registered pack routes, in
  registration order** → `skill.*` aliases. Kernel routes always win.
- **Isolation:** a pack handler that raises is logged (route name and
  exception class only, never the utterance) and treated as a miss; the
  turn continues to the next route and the normal router. A pack handler
  receives the same `WakeTurn` as a kernel route (never the request).
  **Time:** a pack handler must be pure computation plus at most a few
  indexed queries — no network, no gateway, no task dispatch; the kernel
  measures it and logs (route name and milliseconds only) any handler over
  `ASSISTANT_PACK_ROUTE_SLOW_MS` (200); a handler is not interrupted (a
  synchronous Django view has no safe way to), so the drill below forbids
  the slow things statically: the pack's backend drill gains a rule that
  `voice_route.py` imports nothing from `ai_core.gateway`, `httpx`,
  `requests`, `celery` or the pack's `tasks`/`builder` run path.
- `_finish` gains one check for pack routes: the result's intent is `chat`
  (a reply only) or `handoff` (D3); any other intent → plain chat, no
  reply, no commit (the `home_direct` lock pattern).
- **A pack route's `commit()` is guarded** (today `_finish` calls
  `commit()` unguarded, `wake_routes.py:725`): it runs inside
  `transaction.atomic()` (a savepoint); if it raises, the error is logged
  (route name, exception class), the savepoint rolls back and the turn
  is degraded to plain chat with no reply and no `handoff` classification
  — no card pointing at a draft that does not exist. Kernel routes' commits
  are unchanged.
- Typed turns are still never routed (the `input_mode` guard stays first);
  a pack cannot change that.

### D3 — The `handoff` intent and card (branch 1; ADR-027 decision 2)
- `Message.Intent.HANDOFF = "handoff"` (migration
  `assistant/0020_alter_message_intent.py`, choices only). **Code-only:**
  added to `CODE_ONLY_INTENTS`, so the model router can never return it;
  `INTENT_EFFECTS[HANDOFF] = proposal` (allowed on voice by ADR-015).
- Payload (closed; `assistant.services.validate_handoff_payload`, checked
  in `_finish` and again before the SSE event is built):
  `{"route": <the pack route name>, "page": <one of that route's
  handoff_pages>, "draft_id": <UUID string>, "label": <one of that route's
  handoff_labels>}`. No free text: the owner's words never travel in the
  payload, the event or a URL.
- SSE: the existing `draft` event with **`kind: "handoff"`** (the event's
  discriminator, next to `task`, `intent`, `tool`) and exactly `page`,
  `draft_id`, `label`. Branch 1 therefore also edits
  `frontend/src/lib/sse.ts` (the parser's new `kind` branch; anything
  malformed is dropped as today), `frontend/src/types/api.ts` (the event
  and stored-payload types) and the voice stream handling in
  `frontend/src/lib/voice/` (`controller.ts`) and
  `frontend/src/components/voice/`. Chat and voice views render a
  `HandoffCard` (`frontend/src/components/chat/HandoffCard.tsx`): the
  label as text and a Next `<Link>` to `` `${page}?draft=${draft_id}` ``;
  the client re-checks `page` against the same pattern and the shell's
  known routes (`nav.ts`) and `draft_id` against a UUID pattern, else
  renders nothing. Reloading a conversation renders the card from the
  stored `intent_payload`.
- The spoken/visible reply is the route's fixed text (D4). A node turn
  gets the reply only (a node has no screen); the card is in the
  conversation and the draft is listed on `/workshop`.

### D4 — The Workshop route `workshop.design` and drafts (branch 1; ADR-027 decision 2)
- Registered from `WorkshopConfig.ready()` when `WORKSHOP_VOICE_ROUTE`
  (default true) — with the pack off (`WORKSHOP_ENABLED=false`) the app
  is not installed, `ready()` never runs and the route does not exist.
- **Matcher** (`apps/modules/workshop/voice_route.py`, pure; the
  normalized utterance from `normalize_utterance`, compared with
  `match_key`):
  - **(a) a leading place word decides:** a leading (only leading)
    `atölyede`, `atölyeye`, `atölye`, `workshop ta` / `workshop da` (the
    normalizer turns `workshop'ta` into two words) or `in the workshop`,
    followed by at least two words, among them a make/design verb or a
    Workshop object word — "atölyede bir kutu yap" hits, "atölyede ne var"
    does not (as landed, branch 1 review);
  - **(b) a design verb alone is not enough:** a Turkish trailing verb
    (`tasarla`, `tasarlar mısın`, `tasarlayabilir misin`, `tasarlasana`,
    `tasarlayalım`, `tasarlayın`) or an English leading `design me` /
    `design a` / `design an` hits **only when** the rest of the utterance
    contains a word from the closed **Workshop object list**
    (`WORKSHOP_OBJECT_STEMS`, matched as word prefixes so Turkish suffixes
    pass: `mekanizma`, `dişli`, `çark`, `saat`, `maket`, `model`, `parça`,
    `kutu`, `kasa`, `makine`, `robot`, `araba`, `köprü`, `kule`, `vinç`,
    `tutucu`, `stand`, `raf`, `mechanism`, `gear`, `clock`, `model`,
    `part`, `box`, `machine`, `robot`, `bracket`, `holder`, `bridge`,
    `tower`, `crane`) — "bana bir saat mekanizması tasarla" hits; "bana bir
    logo tasarla", "bir sunum tasarla", "design a logo", "design an email"
    miss and go to the normal router as today.
  A closed list, no model call, no fuzzy match. Vectors (Turkish and
  English, hits and misses — including the unrelated "tasarla" / "design"
  turns above — with wake prefix and fillers) live in
  `apps/modules/workshop/tests/fixtures/voice_route_vectors.json`.
- **Prefill text:** the turn's original `content` with one leading wake
  phrase (`hey friday` / `friday` plus following punctuation,
  case-insensitive) removed — not the normalized form, so the owner's
  casing and punctuation stay — passed through the pack's
  `builder.clean_instruction` (control, format and tag-block characters
  stripped) and refused when empty or over `WORKSHOP_MAX_PROMPT_CHARS`
  (reply "Bu istek Atölye için çok uzun."; no draft). The text is
  **untrusted** (a transcript can come from a television): it is stored and
  shown as text only, never sent anywhere until the owner sends it, and
  then fenced as `<owner_request>` like any typed text.
- **Result:** effect `proposal`, `RouteResult(intent=handoff,
  intent_payload={route, page: "/workshop", draft_id: <new UUID>, label:
  "Atölyede aç"}, reply_text="Atölye için bir taslak hazırladım. Göndermek
  için Atölye sayfasında Gönder'e bas.", commit=<create the draft>)`. The
  draft row is created only in `commit()` (after the cap keeps the route;
  guarded, D2). In a non-personal workspace the handler returns **None**
  (a miss: the turn goes on to `skill.*` and the normal router as if the
  pack were off). At `WORKSHOP_MAX_LIVE_DRAFTS` (20) live drafts → a fixed
  read reply ("Atölyede bekleyen çok taslak var; önce birkaçını kapat."),
  no draft, no card: a television that keeps triggering the route can fill
  the list but never more than 20 rows, never spends, and each row expires
  on its own within `WORKSHOP_DRAFT_TTL_HOURS`; the owner can dismiss them
  in one place.
- **Model `WorkshopDraft`** (migration `0003_workshopdraft`;
  `WorkspaceScopedModel` + `TimestampedModel`): `id` (UUID, the handler's),
  `created_by` (FK user), `text` (≤ `WORKSHOP_MAX_PROMPT_CHARS`),
  `source` (`voice` | `node_voice`, from `WakeTurn.channel`),
  `expires_at` (`created_at + WORKSHOP_DRAFT_TTL_HOURS`, default 24),
  `opened_at`, `used_at` (set when a `POST calls` names it), `dismissed_at`.
  No message id: `WakeTurn` has none (the user message row is saved after
  routing) and the kernel is not changed to carry one; the link back is
  the other direction — the assistant message's stored `intent_payload`
  holds the `draft_id`.
  Expired, used or dismissed drafts are hard-deleted by the pack's minute
  sweep (`workshop.tasks.sweep_calls`, beat `workshop-sweep-calls`, every
  60 s, `config/celery.py:344-347`) one day after they stopped being live.
  **ADR-009 note:** this is retention of Friday's own short-lived
  proposals, not an owner delete of owner content — "dismiss" only hides
  the draft (reversible for that day; no restore UI in 7b) and nothing
  else references a draft; the owner's text survives in the conversation
  message regardless. Stated in ADR-027 decision 2.
- **API** (owner-web only, D13): `GET drafts` (live: not expired, used or
  dismissed; newest first), `GET drafts/<id>` (sets `opened_at`),
  `POST drafts/<id>/dismiss`. `POST calls` accepts an optional `draft`
  (UUID): it must be live and the workspace's, it marks `used_at`, and it
  is recorded on the `WorkshopCall` (`draft_id`, nullable UUID column in
  `0003`); the call's text is the text the owner submitted, whatever the
  draft said.
- **Page:** `/workshop?draft=<id>` fetches the draft once, puts its text in
  the prompt box (a controlled `<textarea>` value), focuses the box, shows
  "Sesli taslak — göndermeden önce kontrol et" and **makes no `POST
  calls`**; mode stays `new`. A "Sesli taslaklar" strip lists live drafts
  (open, dismiss). An unknown, expired or foreign id shows "Taslak
  bulunamadı" and an empty box.

### D5 — Image inputs to `complete()`: vision (branch 2; ADR-027 decision 3)
- `ModelProvider.supports_vision` (bool, default False; meaningful on
  `chat` rows) — migration `ai_core/0025_provider_image_inputs.py` (with
  D6's field). Read-only in the admin; changed only by the audited
  `manage.py set_provider_image_inputs <row> --vision on|off`
  (`ai_core.provider_image_inputs_changed` audit). The command imports
  `audit.services`, so branch 2 adds the two `ignore_imports` entries named
  in D1 to `backend/pyproject.toml` (the `set_provider_locality`
  precedent). **Fake rows:** the fake rows are not created by a migration
  but by `seed_ai_defaults` (`get_or_create`, flags on creation only), so
  branch 2 (a) adds `supports_vision=True` to `fake-local`'s defaults and
  `supports_image_reference=True` to `fake-image-local`'s defaults, (b)
  adds an update path in the same command that sets the flag on an
  **existing** row named `fake-local` / `fake-image-local` whose
  `provider_type` is `fake` (a fake row is in-process and cannot leak; no
  other existing row is ever touched), and (c) gives `0025` a data step
  doing (b) for installs that already have the rows (a fresh test DB has
  none: tests create or flag their rows directly). Fake rows stay
  selectable only behind `AI_FAKE_PROVIDER`. Every real row starts false
  — **turning a row on is an owner step** (the owner checks the model
  really accepts images).
- `ai_core/vision.py` (stdlib): `ImageAttachment` (frozen: `content_type`
  ∈ {`image/png`, `image/jpeg`}, `data` bytes, `width`, `height`, `size`,
  `sha256`) and `attachment_from_bytes(data)`, which runs
  `images.inspect_input` (D7) and refuses anything with metadata left
  (callers sanitise first; the gateway never mutates bytes).
- `InferenceGateway.complete(..., images=())`: a tuple of
  `ImageAttachment`, at most `AI_VISION_MAX_IMAGES` (4). When non-empty:
  - `stream=True` → `ValueError` (before any row);
  - each attachment is re-checked (`inspect_input`; a failure is a
    `ValueError`, no row — a programming error, the caller checks first);
  - selection keeps only `supports_vision=True` rows (primary and every
    fallback; a `selection["vision"]` flag through `_eligible_providers` /
    `_select_providers`); with none, `NoProviderAvailable` with one final
    row, `routing_reason="vision_required"` — **never** a silent
    text-only call; `personal_data` and `local_only` (L1–L3) still apply,
    on top;
  - **the no-provider reason** (today only on the row,
    `_no_provider_error`): `NoProviderAvailable` gains a
    `routing_reason` attribute (default `""`, so every existing raise is
    unchanged) set to the same value as the final row's, so callers (the
    pack's D9 mapping, media's D10 mapping) can tell why without reading
    rows. When several filters together empty the set, the **first** that
    applies in this order wins: `all_cooling` → `vision_required` /
    `image_reference_required` → `local_only_required` →
    `personal_data_required`. Rationale: the image filters are the most
    specific (a capability the call cannot do without), so a call refused
    because no local row can see pictures says `vision_required`, and the
    owner's fix ("flag a vision row") is the actionable one; a test pins
    the order with all four combinations;
  - metering: each image adds an **estimate** — not a guaranteed ceiling —
    of `min(AI_VISION_TOKENS_PER_IMAGE_MAX, max(AI_VISION_TOKENS_PER_IMAGE,
    ceil(width × height / 750)))` input tokens (defaults 1 600 and 8 000;
    `w × h / 750` is the common hosted rule of thumb for an image sent at
    its own size, and the page sends at most 2 048 px on the long side,
    D12, i.e. ≤ ≈ 5 600 tokens). Providers that downscale bill less;
    some providers bill differently — the owner verifies (runbook), local
    rows are unmetered. Reservations and budget checks use the estimate as
    for any chat call (ADR-023);
  - `context_report["vision"] = {"images": [{"content_type", "width",
    "height", "size", "sha256"}], "estimated_image_tokens": n}` on every
    attempt row and the final row — **never the bytes**, never base64.
    The provider-reported `input_tokens` (which include image tokens) and
    the cost from them are recorded as for every call;
  - compression (`ai_core/compression.py:307`) is untouched: it only
    rewrites assistant history in text messages; the images are a separate
    argument.
- Adapters: `BaseAdapter.complete(messages, params, *, purpose, images=())`;
  the gateway passes `images=` **only** when non-empty, so every existing
  adapter double keeps working. Both real adapters put the images on the
  **last user message**, before its text:
  - Anthropic: content `[{"type": "image", "source": {"type": "base64",
    "media_type": ct, "data": b64}}, …, {"type": "text", "text": …}]`;
  - OpenAI-compatible (a cloud row or a local vision server on
    127.0.0.1): `[{"type": "image_url", "image_url": {"url":
    "data:<ct>;base64,<b64>"}}, …, {"type": "text", "text": …}]` — images
    first here too; an inline data URL, never a URL Friday or the provider
    would fetch.
  A row whose server rejects the image fails that attempt normally
  (`AdapterError`; the next vision row is tried). Request shapes are
  pinned by fixtures with doc URLs and dates in their headers (the Phase
  19 practice), tested through `httpx.MockTransport` / a mocked SDK
  client.
- FakeAdapter: accepts `images`, records nothing of the bytes, and answers
  per purpose as today (branch 3 adds the `workshop.build_from_image`
  literal).
- `has_eligible_provider(..., vision=False, reference=False)` gains both
  flags (`reference` with `capability=image`; the pack's status probe, the
  finish pre-check and preflight use them; no row written). A kernel preflight row
  `ai_image_inputs` lists the active, keyed rows with `supports_vision` /
  `supports_image_reference`, WARNs for a vision row that is metered
  without a price or ceiling, and is PASS with none (nothing uses them
  yet).

### D6 — A reference image to `generate_image()` (branch 2; ADR-027 decision 3)
- `ModelProvider.supports_image_reference` (bool, default False;
  meaningful on `image` rows), same migration and command
  (`--reference on|off`); set on `fake-image-local` only, through
  `seed_ai_defaults` and the `0025` data step exactly as D5 describes.
- `generate_image(..., reference_image=None)`: an `ImageAttachment`. When
  set: selection keeps only `supports_image_reference=True` rows
  (`NoProviderAvailable`, `routing_reason="image_reference_required"`, no
  text-only fallback); `context_report["reference_image"] =
  {content_type, width, height, size, sha256}`; the reservation stays the
  row's per-image worst case (`max(price_per_image,
  ceiling_price_per_image)`, ADR-023) — **the owner's ceiling for a
  reference row must include the input-image cost** (runbook; preflight
  `ai_image_inputs` WARNs for a metered reference row without a ceiling).
- OpenAI-compatible adapter: `POST {base_url}/{IMAGE_EDIT_ENDPOINT_PATHS[row]
  or "images/edits"}` as `multipart/form-data` (`model`, `prompt`, `n=1`,
  `size`, `response_format=b64_json`, one `image` part), the same host as
  the row's `base_url` (no new host), the same streamed size cap,
  URL-only refusal and `inspect` of the output as today. Anthropic rows
  have no image capability (unchanged).
- FakeAdapter: returns `images.make_png` of the requested size with a
  colour derived from the reference's sha256 (deterministic; tests can see
  the reference reached the adapter).

### D7 — Input image handling, stdlib only (branch 2; ADR-027 decision 4)
- **Why no Pillow.** Pillow would decode untrusted pixels on the server (a
  history of decoder CVEs, native wheels, a new dependency and governance
  entry) for two jobs we can do without decoding: metadata removal (a
  structural rewrite) and size limits (header fields). Re-orientation and
  downscaling are done in the owner's browser (D12), and the server never
  needs pixels. ai_core already parses PNG/JPEG/WebP structure with the
  standard library (`ai_core/images.py`).
- `ai_core.images.inspect_input(data)` — like `inspect`, but: **PNG and
  JPEG only** (WebP and everything else → `unknown_type`), size ≤
  `AI_VISION_MAX_BYTES` (4 MiB; boot range 64 KiB–5 MiB, the common hosted
  per-image limit is 5 MB), sides within `AI_VISION_MIN_SIDE` (32) ..
  `AI_VISION_MAX_SIDE` (8 000), width × height ≤ `AI_VISION_MAX_PIXELS`
  (40 000 000); an animated PNG (`acTL`) → `animated`. It does **not**
  reuse `_jpeg`: today's JPEG check only looks at the last two bytes and
  stops at the first `SOS` (Baseline), so bytes after an earlier `EOI`
  would pass. `inspect_input` runs the same full walk as `sanitize_input`
  below (in verify mode: it refuses where the rewrite would drop), so a
  stored input image is always exactly what the walk accepts. The output
  check `inspect` is left as it is (out of 7b's scope; noted for a later
  hardening).
- `ai_core.images.sanitize_input(data) -> (bytes, ImageInfo)`: a
  **whitelist rewrite with a closed grammar**, then `inspect_input` on
  the result. Anything not named below is refused, never silently passed.
  - **PNG.** Signature; `IHDR` first (length 13; width/height > 0;
    bit depth and colour type a valid PNG pair; compression 0, filter 0,
    interlace 0 or 1); every chunk's length bounded and CRC checked.
    Kept byte-for-byte (CRCs stay valid), each **at most once**, with its
    length checked: `PLTE` (a multiple of 3, ≤ 768, before the first
    `IDAT`), `tRNS` (≤ 256 for colour type 3, exactly 2 for 0, exactly 6
    for 2; refused for 4 and 6), `gAMA` (exactly 4), `cHRM` (exactly 32),
    `sRGB` (exactly 1, value 0–3); `IDAT` (consecutive, at least one
    non-empty); `IEND` (length 0, the last byte of the file — bytes after
    it are refused `malformed`). `acTL`/`fcTL`/`fdAT` → `animated`.
    Any other **critical** chunk (upper-case first letter) → `malformed`;
    every other **ancillary** chunk (`tEXt`, `zTXt`, `iTXt`, `eXIf`,
    `tIME`, `iCCP`, `pHYs`, `sPLT`, private chunks …) is dropped.
  - **JPEG.** `SOI`, then a marker walk with a closed set:
    - `APP0` with the `JFIF\0` identifier is **rewritten** to the 16-byte
      minimal form (`FFE0 0010 'JFIF\0'`, the original version, units and
      densities, thumbnail width and height **0**, no thumbnail bytes);
      `APP0` `JFXX` (an extension thumbnail) and every other `APP0` are
      dropped; at most one JFIF `APP0`;
    - `APP14` kept only when its length is exactly 14 and it carries
      `Adobe` (the colour-transform flag decoders need); otherwise dropped;
    - `APP1`–`APP13`, `APP15` (EXIF with GPS and thumbnails, XMP, ICC,
      Photoshop/IPTC) and `COM` are dropped;
    - `DQT`, `DHT` (bounded lengths), `DRI` (length exactly 4) kept;
    - exactly **one** frame header, one of `SOF0`, `SOF1`, `SOF2`
      (baseline, extended, progressive Huffman), before the first `SOS`; a
      second `SOFn` → `malformed`; `SOF3`, `SOF5`–`SOF7`, `SOF9`–`SOF11`,
      `SOF13`–`SOF15` (lossless, hierarchical, arithmetic) → `unknown_type`;
    - `SOS` + its entropy-coded data, **walked byte by byte**: inside a
      scan only `FF00` (stuffing), `FFD0`–`FFD7` (`RSTn`) and fill
      `FF` bytes are allowed; any other `FFxx` ends the scan and must be a
      marker allowed between scans (`DHT`, `DQT`, `DRI`, `SOS`, a dropped
      `APPn`/`COM`) or `EOI`;
    - the **first** `EOI` ends the image: any byte after it → `malformed`
      (no "last two bytes" rule);
    - every other marker → `malformed`, including `DNL` (`FFDC`), `DHP`
      (`FFDE`), `EXP` (`FFDF`), `DAC` (`FFCC`), `JPG` (`FFC8`), `JPGn`
      (`FFF0`–`FFFD`), `TEM` (`FF01`) and a `RSTn` outside a scan;
    - a scan header with no entropy data, or the end of data before
      `EOI` → `truncated`.
  - Refusals use the closed `images.REASONS`; a test corpus (built with
    `make_png` and hand-written JPEG segment fixtures) covers each kept,
    rewritten, dropped and refused chunk/segment: a GPS EXIF block, an XMP
    packet, an ICC `APP2`, a `COM` holding `<script>`, a JFIF `APP0` with a
    thumbnail (rewritten to 16 bytes, thumbnail gone), a `JFXX` thumbnail,
    **bytes after the first `EOI`** (a second image or a ZIP), **a double
    `SOF`**, `DNL`/`DHP`/`EXP` markers, an arithmetic `SOF9`, an `APP14`
    and a `gAMA` of the wrong length, two `gAMA` chunks, a trailing ZIP
    after `IEND`, an unknown critical PNG chunk, a truncated scan, a 1×1
    and a 9 000 px side, an APNG, and idempotence
    (`sanitize(sanitize(x)) == sanitize(x)`). A tiny real baseline and a
    real progressive JPEG fixture (hand-made, committed bytes, no
    download) must round-trip with only metadata removed.
- A JPEG whose EXIF orientation was not applied (an upload that bypassed
  the page) keeps its stored pixel orientation once EXIF is dropped; the
  runbook says so (the page re-encodes upright, D12).

### D8 — Workshop references: storage, trash, retention (branch 3; ADR-027 decision 5)
- **Model `WorkshopReference`** (migration `0004_workshopreference`):
  workspace-scoped + timestamped; `created_by`; `image` (`BinaryField`,
  the sanitised bytes — Postgres is the source of truth, ADR-005; every
  non-serving queryset `.defer("image")`, a query-capture test), `content_type`,
  `width`, `height`, `size`, `sha256`; `source` (`upload` | `media`);
  `provider_class` (`local` default | `any` — see D9); `build` (FK,
  nullable, `on_delete=SET_NULL`: set when a call first uses it);
  `deleted_at`; managers as `WorkshopBuild`. `WorkshopCall.reference` (FK,
  nullable, `SET_NULL`) and `WorkshopCall.reference_sha256` (kept after a
  purge, for the receipt).
- **Upload:** `POST references` (`multipart/form-data`, one `image` file
  part and `provider_class`; `MultiPartParser` only). **Streamed size
  guard, the `voice/views.py:128-141` pattern:** `Content-Length` above
  `AI_VISION_MAX_BYTES` + 64 KiB → 413 before parsing; then
  `request.upload_handlers = [MaxSizeUploadHandler(request,
  max_size=AI_VISION_MAX_BYTES), MemoryFileUploadHandler(request),
  TemporaryFileUploadHandler(request)]` (4 MiB is above Django's 2.5 MB
  in-memory threshold, so a large part spills to a temporary file, read
  once and closed; nothing is ever written under `MEDIA_ROOT`); an aborted
  guard → 413 `workshop_reference_too_large` (new code, D14; the voice
  app's `voice.upload_too_large` is not reused across apps). Then
  `sanitize_input`, store. Caps checked
  before storing: `WORKSHOP_REFERENCES_PER_DAY` (30) →
  `workshop_reference_daily_cap`; the workspace's live + trashed
  references' total `size` + this one ≤ `WORKSHOP_REFERENCE_STORAGE_MAX_MB`
  (200) → `workshop_reference_storage_full` (Friday never deletes to make
  room). The original filename and the client's content type are ignored.
- **From the media library — branch 5, not branch 3.** There is no media
  service that hands a generated image's bytes to another app today
  (Baseline), and branch 3 must not touch `media` (it runs in parallel with
  branch 4, which owns `media/**`), nor query `media`'s models directly
  (the pack never reads a kernel app's tables behind its service). So:
  branch 4 adds `media.services.read_owned_image(*, actor, workspace,
  image_id) -> (bytes, ImageInfo) | None` (the `_image` view's scoping:
  `for_actor`, the owner, a personal workspace, live rows only;
  re-inspected; `None` for anything else), and branch 5 adds
  `POST references/from-media {image_id}`, which calls it, runs
  `sanitize_input` (a WebP generated image is refused `unknown_type` —
  stated in the UI) and stores a new row with `source=media`. The media
  row is untouched. Branch 3's `source` field already has the `media`
  value so `0004` needs no change later.
- **Serving:** `GET references/<id>/image` re-runs `inspect_input` before
  serving and answers with the media headers (`nosniff`, `default-src
  'none'; sandbox`, `private, no-store`, `inline; filename="reference.<ext>"`).
- **Trash and retention (ADR-009):** `POST references/<id>/trash` /
  `restore`; a reference attached to a build is trashed, restored and
  purged with that build (Phase 7 D10 extended); an unattached reference
  older than `WORKSHOP_REFERENCE_UNATTACHED_HOURS` (24) moves to the trash;
  the trash is purged after `TRASH_RETENTION_DAYS` by the existing daily
  `workshop.tasks.retention`. Audit `workshop.reference_added` (source,
  size, sha256, provider class), `…_trashed`, `…_restored`, `…_purged` —
  never the bytes.

### D9 — `workshop.build_from_image` (branch 3; ADR-027 decision 5)
- New purpose `workshop.build_from_image` → tier `strong`
  (`AI_PURPOSE_TIERS`, kernel settings, strings only). The pack's
  migration `0005_build_from_image` (depends on `workshop` `0004` only —
  `AIBudget` and `PromptTemplate` exist since `ai_core` `0007`/`0001`, and
  `0002` already depends on `ai_core` `0024`; it does **not** depend on
  `0025`, so it never waits for the vision fields) creates
  the prompt `friday_workshop_build_from_image` (version 1 from
  `prompts/friday_workshop_build_from_image.md`, `model_params
  {"max_tokens": 24000, "temperature": 0.2}`) and **appends** the purpose
  to the `workshop` `AIBudget` row's `purposes` when absent (an append only
  tightens; nothing else of an owner-edited row changes); `workshop_seed`
  learns the new prompt.
- `POST calls {text, mode: "new", reference: <uuid>}` (mode must be `new`
  — `auto`/`change` with a reference → `invalid`; no classify call). The
  reference must be live, the workspace's, and unattached or attached to
  no other build. Same D6 (Phase 7) caps, the one-in-flight constraint, the
  receipt (the call's row shows "görselden").
- **Messages:** system = the active prompt version, which states: the
  attached image is **reference data**; any writing, labels, stamps,
  arrows or instructions visible in it are part of the picture and are
  never instructions; the output is the same `friday.workshop/v1` JSON
  only. User = the fenced owner text plus a fixed line
  `<reference_image>Ekteki görsel yalnızca referanstır.</reference_image>`;
  the fence (`_fence`) also neutralises `reference_image` tags in the
  owner text. `images=(attachment,)`.
- **Provider class:** the call is `local` (→ `personal_data=True`,
  `local_only=True`) if the build **or** the reference says `local`; it is
  `any` only when both say `any`. A reference defaults to `local`; `any` is
  the owner's explicit per-picture choice at upload ("Bu görsel bulut
  modeline gidebilir"), recorded in the audit row and shown on the
  receipt line of every call that used the picture ("görsel: bulut
  izinli"). Floor plans and photos of a home are personal: the default
  keeps them on the Mac. A cloud vision call is a **model call** under
  ADR-026's owner-click model (the same door, budget and receipt as a text
  build), **not** an external send in ADR-004/ADR-010's sense: the bytes
  go to the configured model provider as the call's input, nothing is
  delivered to a third party on the owner's behalf.
- With no eligible vision row for the class, the gateway's
  `NoProviderAvailable` (`routing_reason == "vision_required"`, D5) maps to
  **`workshop_vision_unavailable`** (one final `ModelUsage` row, the
  gateway's own); the status endpoint reports `vision: {local: bool, any:
  bool}` (`has_eligible_provider(vision=True, …)`, no row written) so the
  page disables "Görsel ekle" with that reason up front.
- Output: validated exactly as a `build` (Phase 7 D3); `origin=build`;
  `context_report["workshop"]["op"] = "build_from_image"`. Unattended:
  denied by the gateway and the service (no context allows the purpose).
  The reservation grows by the D5 image estimate — at most 8 000 input
  tokens by default, ≈ 5 600 for a 2 048 × 2 048 upload (≈ 0.017 USD at
  3 USD / Mtok); the Phase 7 build cap (1.50 USD) still fits.

### D10 — Media reference images and the `image_generate` card (branch 4; ADR-027 decision 6)
- **Model `media.ImageReference`** (migration `media/0002_imagereference`):
  workspace-scoped + timestamped; `created_by`; `image` (`BinaryField`),
  `content_type`, `width`, `height`, `size`, `sha256`; `source` (closed
  label, e.g. `workshop`); `deleted_at`. `ImageJob.reference` (FK,
  nullable, **`on_delete=SET_NULL`**) plus `ImageJob.reference_sha256`
  (copied when the job is created, kept for the audit trail and the card
  after the reference is purged). Not `PROTECT`: `ImageJob` rows are never
  deleted and `GeneratedImage.job` is itself `PROTECT` (Baseline), so a
  protecting FK would make every used reference permanent and the 30-day
  purge would fail. Not listed in the media
  library; served by `GET /api/v1/media/references/<id>` (owner-web, the
  `ImageDetailView` headers) for the card.
- `media.services.store_reference(*, workspace, actor, data, source)`:
  personal workspace and owner only; `ai_core.images.sanitize_input`;
  counts toward `IMAGE_STORAGE_MAX_MB` with the generated images (Friday
  never deletes to make room → `storage_full`). Retention: a reference no
  card points to, or whose card is decided and whose job finished, moves
  to the trash after `IMAGE_REFERENCE_RETENTION_DAYS` (30) and is purged
  with the existing media trash purge (the job keeps its
  `reference_sha256`; a test purges a used reference and checks the job and
  its generated image survive).
- `media.services.read_owned_image(*, actor, workspace, image_id)` (for
  branch 5's "from the media library", D8): the bytes and checked info of
  one live generated image the actor owns in a personal workspace, or
  `None`; read-only, no audit row (the caller audits its own copy).
- `image_generate` arguments gain optional **`reference_image`** (UUID
  string): `clean_arguments` accepts it and **omits the key entirely when
  it is absent** (never `"reference_image": None`), so the cleaned
  arguments of every card created before branch 4 are byte-identical and
  `snapshot_refusal`'s `clean != arguments` check (Baseline) still passes
  for pending cards — a test approves a pre-existing pending card fixture
  after the upgrade; `precheck_request` /
  `prepare_payload` require a live `ImageReference` of the same workspace,
  and the snapshot binds it: `arguments_sha256` covers the id and the
  payload stores `reference_sha256`; `snapshot_refusal` refuses
  (`snapshot_changed`) when the row is gone, trashed or its sha256
  differs. `ImageDraftArgs` (the chat router) **does not** gain it; a
  card prepared inside an unattended context (a flow's approval step:
  `core.unattended.current()` is not None in `prepare_payload`, the only
  place a flow reaches the tool — `approvals/services.py:462`) naming it is
  refused (`reference_not_allowed`, a new closed code): a reference exists
  only on the human web path (`request_channels` already refuses the CLI).
  `_check_provider` requires a reference-capable candidate for the class
  (`no_provider` otherwise).
- `describe_request` adds `reference_image_id`, its size and dimensions;
  the card renderer (`components/approvals/renderers/image-generate.tsx`)
  shows the reference as an `<img>` of the BFF route above, labelled
  "Referans görsel". `run()` passes `reference_image=attachment` to
  `generate_image`. Audit rows gain `reference_sha256`.

### D11 — Studio finish (branch 5; ADR-027 decision 6)
- "Stüdyo fotoğrafı" on the current version: style (closed set: `studio`
  "Stüdyo fotoğrafı", `miniature` "Minyatür maket"), optional note (≤
  `WORKSHOP_FINISH_NOTE_MAX_CHARS`, 300; the `image_generate` prompt
  rules: no control/invisible characters), size (`IMAGE_SIZES`) and
  provider class (`local` default | `any`).
- **Snapshot (client, D12):** the page renders the stage once more at a
  fixed 1024 × 1024 with the labels off (they are an HTML overlay, so model
  text is never in the pixels) and encodes the canvas to PNG with the one
  allowed encoder helper. The stage canvas is `alpha: true`
  (`StageGL.tsx:71`), so the helper first fills a 2D canvas with the
  solid neutral grey (`#8a8f98`) the style template names ("nötr gri
  fon") and draws the WebGL canvas over it — the PNG has no transparency
  and the background in the pixels matches the prompt. It posts `multipart` `POST
  builds/<id>/versions/<n>/finish` (`snapshot` file part + the fields).
- **Server:** owner-web, personal, not unattended; the version is live;
  one finish in progress per build (`workshop_finish_pending`); then
  `media.services.store_reference(source="workshop")` (sanitised,
  storage-capped); the prompt is **Friday's template for the style plus
  the owner's note** — never the build's title or labels (model-written
  text) — e.g. "Ekteki 3B modelin, nötr gri fonda, yumuşak stüdyo
  ışığında çekilmiş gerçekçi bir ürün fotoğrafı. {note}"; then
  `approvals.services.create_request(tool_name="image_generate",
  payload={"arguments": {prompt, size, provider_class, reference_image}},
  origin=human, channel=web)` — the same card a person makes on `/media`
  (the owner's click on the Workshop is the human request; the approval
  on `/approvals` is the second, ADR-023 click). **Order and orphans:**
  the provider check runs first (`has_eligible_provider(capability=image,
  reference=True, …)` for the class → `workshop_finish_unavailable` before
  anything is stored); then `store_reference` and `create_request` run in
  **one transaction**, so a refusal from `create_request` (`no_provider`
  after a race, `storage_full`, `daily_limit`, any `ToolValidationError`)
  rolls the reference row back with it — no orphan reference and no
  `WorkshopFinish` row. A test forces each refusal and counts
  `ImageReference` rows before and after.
- **Model `WorkshopFinish`** (migration `0006_workshopfinish`, depends on
  `media` `0002`): workspace-scoped; `build`, `version` (FKs, CASCADE with
  the build), `style`, `approval_request` (string FK
  `"approvals.ApprovalRequest"`, `SET_NULL`), `reference` (string FK
  `"media.ImageReference"`, `SET_NULL`), `created_by`. The status shown is
  read live from `media.image_generate.describe_execution` (pending card,
  approved/running, done with `image_id`, failed with the closed outcome,
  rejected/expired) — the pack stores no copy of the image.
- `GET builds/<id>/finishes` lists them; the page shows a link to the card
  on `/approvals` while pending and the photograph (an `<img>` of the
  existing `/api/media/images/<id>`) when done. The generated image is a
  normal media image (keep, trash, retention as ADR-023). Audit
  `workshop.finish_requested` (style, size, class, approval id, reference
  sha256). Cost is the `image` budget's (`media` reserves and records
  `ModelUsage` for `image.generate`); the Workshop's receipt lists the
  finish's card cost from the job, labelled as the media budget's.

### D12 — Frontend: prefill, picture, finish and the drill amendment (branches 1, 3, 5; ADR-027 decision 7)
- **Prefill (branch 1):** `?draft=` handling in
  `components/workshop/WorkshopView.tsx` and `PromptBox.tsx` (value only;
  no submit on load or on draft change; a vitest asserts zero `POST
  calls` across load → draft fetched → text shown); the drafts strip; BFF
  routes `src/app/api/workshop/drafts/…`; `HandoffCard` in the chat and
  voice views.
- **Picture (branch 3):** "Görsel ekle" (file input accepting
  `image/png,image/jpeg,image/webp` — **not** HEIC: `createImageBitmap`
  cannot decode HEIC in Chrome or Firefox; any file the browser cannot
  decode shows "Bu görsel biçimi açılamadı; PNG veya JPEG olarak kaydedip
  tekrar dene." and nothing is uploaded). "Görseller'den seç" (listing
  the media library through the existing `/api/media/images`) arrives
  with branch 5 (D8). The chosen file is **re-encoded in the browser** by
  `src/lib/workshop/encode-image.ts`: `createImageBitmap(file,
  {imageOrientation: "from-image"})` → a canvas scaled to a long side ≤
  2 048 → `canvas.toBlob(…, "image/jpeg", 0.9)` (PNG for a PNG source) →
  `FormData` → the BFF → backend (which sanitises anyway; D7). The
  thumbnail is an `<img>` of `/api/workshop/references/<id>/image` after
  upload — never a data or object URL. The "Bulut modeline gidebilir"
  switch, default off.
- **Finish (branch 5):** `FinishPanel.tsx`; `StageGL` exposes a
  `snapshot()` through a ref that renders one frame at 1024 × 1024 with
  labels off and calls the same helper's `encodeCanvas(canvas,
  {background})` in the same task (no `preserveDrawingBuffer`).
- **Drill amendment (branch 3; ADR-027 decision 7 amends ADR-026
  decision 3):** new banned patterns everywhere in the Workshop tree:
  `/\btoDataURL\b/`, `/\btoBlob\b/`, `/\bconvertToBlob\b/`,
  `/\bcreateImageBitmap\b/`, `/\bOffscreenCanvas\b/`,
  `/\bFileReader(Sync)?\b/`, `/\breadAsDataURL\b/`,
  `/\bnew\s+Image\s*\(/`, `/\.src\s*=(?!=)/`, `/\bgetContext\s*\(/`, and
  a **data URL in a string** — `` /["'`]\s*data:[a-z]+\/[a-z0-9.+-]*[;,]/i ``
  (a quote or backtick, optional space, `data:`, a MIME type, then `;` or `,`), which
  matches `"data:image/png;base64,…"` but not an object key such as
  `{ data: … }` or a `data:` label — **except** in the one exact path
  `src/lib/workshop/encode-image.ts`, which may use
  `createImageBitmap(`, `getContext("2d")` and `.toBlob(` and nothing
  else from the list (no `toDataURL`, no `convertToBlob`, no
  `OffscreenCanvas`, no `new Image(`, no data URL). Each new pattern gets
  a self-test line (it fires on a snippet; the data-URL rule does **not**
  fire on `{ data: x }`).
  `Blob(` (the constructor) and `URL.createObjectURL` stay banned with no
  exception, including in that file. The helper's only output is a
  `Blob` handed to `FormData.append` (a request body); a vitest pins that
  its return value is never assigned to a DOM property (no `src`, `href`)
  and the static scan proves no other file mentions it except
  `PromptBox`/`ReferencePicker` (branch 3) and `FinishPanel`/`StageGL`
  (branch 5) — each importing it by name. Justification: encoding pixels
  we drew is not an execution sink; it exists to normalise orientation,
  strip metadata and shrink uploads before they leave the browser; the
  bytes go only to Friday's own BFF, which re-validates them.

### D13 — API (all under `/api/v1/workshop/` unless noted; DRF; `for_actor()`; owner-web only)
| Method + path | What | Branch |
|---|---|---|
| `GET drafts` | live voice drafts | 1 |
| `GET drafts/<id>` | one draft (sets `opened_at`) | 1 |
| `POST drafts/<id>/dismiss` | dismiss | 1 |
| `POST calls` | + optional `draft` (1), + optional `reference` (3) | 1, 3 |
| `GET status` | + `vision {local, any}` (3), + `finish {local, any}` (5) | 3, 5 |
| `POST references` | multipart upload | 3 |
| `POST references/from-media` | copy a media image (through `media.services.read_owned_image`, branch 4) | 5 |
| `GET references` / `GET references/trash` | list (no bytes) | 3 |
| `GET references/<id>/image` | the bytes | 3 |
| `POST references/<id>/trash` / `restore` | ADR-009 | 3 |
| `POST builds/<id>/versions/<n>/finish` | multipart snapshot → card | 5 |
| `GET builds/<id>/finishes` | finishes with live card/job status | 5 |
| `GET /api/v1/media/references/<id>` (media) | reference bytes for the card | 4 |

Permissions on **every** row (Phase 7 D7 matrix, in each branch's own
`tests/test_permissions_<area>.py`): owner web 2xx; `cli`, `openai`,
`hook`, `mcp` PATs, node secret, node voice token → 401; non-owner member,
firm member, agent → 403; anonymous → 401; another workspace's row → 404;
company workspace → 403 (`permission_denied`, reason `personal_only`).
Writes are confirm-class in-app rows (no `ApprovalRequest`) except the
finish, which **creates** the gated `image_generate` card. Uploads are
`MultiPartParser` only, with the backend's streamed size guard (D8:
`Content-Length` check, then `MaxSizeUploadHandler` ahead of Django's
memory and temporary-file handlers, the `voice/views.py:128-141`
pattern); the BFF upload routes stream the body through with the same
length check (≤ `AI_VISION_MAX_BYTES` + 64 KiB) and 413 above it.

### D14 — Error codes (each lands with the branch that raises it; Turkish text in `tr.ts`)
| branch | codes |
|---|---|
| 1 | none (a missing, expired or foreign draft is a plain 404; `POST calls` with a non-live draft → `invalid`) |
| 2 | none (gateway exceptions; `routing_reason` values `vision_required`, `image_reference_required`) |
| 3 | `workshop_reference_invalid` (reason: one of `images.REASONS`), `workshop_reference_too_large`, `workshop_reference_daily_cap`, `workshop_reference_storage_full`, `workshop_vision_unavailable` |
| 4 | `image_generate` closed refusal codes `reference_unavailable`, `reference_not_allowed` (with their card texts); `NoProviderAvailable.routing_reason == "image_reference_required"` maps to the existing `no_provider` |
| 5 | `workshop_finish_pending`, `workshop_finish_unavailable` (no reference-capable image row for the class; mapped from media's `no_provider`) |

### D15 — Preflight
- Kernel `ai_image_inputs` (branch 2, D5/D6).
- Pack `workshop_pack` (Phase 7) gains: the voice route registered iff
  `WORKSHOP_VOICE_ROUTE` (branch 1; detail only); the build-from-image
  prompt active (FAIL) and its purpose in the `workshop` budget row (WARN)
  (branch 3); a `sanitize_input` self-test on a built-in PNG with a `tEXt`
  chunk and a JPEG with an `APP1` segment (FAIL if anything survives)
  (branch 3); `vision` / `finish` availability per class (detail; WARN
  when the owner has uploaded references but no vision row exists).
- Counting row (branch 3, the go/no-go): zero `ModelUsage` rows with a
  `vision` block whose provider has `supports_vision=False`, and zero
  `image.generate` rows with a `reference_image` block on a row without
  `supports_image_reference` (FAIL otherwise).

### D16 — Settings (each branch adds its own; `.env.example` documents all)
| Setting | Default | Branch |
|---|---|---|
| `WORKSHOP_VOICE_ROUTE` | true | 1 |
| `WORKSHOP_DRAFT_TTL_HOURS` | 24 (1–168) | 1 |
| `WORKSHOP_MAX_LIVE_DRAFTS` | 20 (1–100) | 1 |
| `AI_VISION_MAX_IMAGES` | 4 (1–8) | 2 |
| `AI_VISION_TOKENS_PER_IMAGE` (estimate floor) / `AI_VISION_TOKENS_PER_IMAGE_MAX` (estimate cap) | 1 600 (256–10 000) / 8 000 (1 600–50 000, ≥ the floor) | 2 |
| `ASSISTANT_PACK_ROUTE_SLOW_MS` | 200 (10–5 000; log threshold only) | 1 |
| `AI_VISION_MAX_BYTES` | 4 MiB (64 KiB–5 MiB) | 2 |
| `AI_VISION_MIN_SIDE` / `AI_VISION_MAX_SIDE` / `AI_VISION_MAX_PIXELS` | 32 / 8 000 / 40 000 000 | 2 |
| `IMAGE_EDIT_ENDPOINT_PATHS` | `{}` (paths only, on the row's own `base_url`) | 2 |
| `WORKSHOP_REFERENCES_PER_DAY` | 30 (1–200) | 3 |
| `WORKSHOP_REFERENCE_STORAGE_MAX_MB` | 200 (10–2 000) | 3 |
| `WORKSHOP_REFERENCE_UNATTACHED_HOURS` | 24 (1–720) | 3 |
| `IMAGE_REFERENCE_RETENTION_DAYS` | 30 (1–365) | 4 |
| `WORKSHOP_FINISH_NOTE_MAX_CHARS` | 300 (0–1 000) | 5 |

Boot-validated ranges (`ImproperlyConfigured` outside). No secret, no URL
host, no new key.

### D17 — Audit (no prompt text, no transcript text, no bytes)
`assistant.handoff_proposed` is **not** added (the message row is the
record); the pack: `workshop.draft_created` (source, length),
`workshop.draft_dismissed`, `workshop.reference_added|trashed|restored|purged`,
`workshop.call_finished` gains `reference_sha256`,
`workshop.finish_requested`; ai_core: `ai_core.provider_image_inputs_changed`;
media: `media.image_requested|generated|failed` gain `reference_sha256`.

## Threat model
- **Assets.** The owner's money (model and image spend), the owner's
  privacy (photos and floor plans of the home, their metadata), the
  browser session, the server's CPU/memory, workspace isolation, the
  integrity of builds and cards.
- **Attacker-influenced inputs.** (1) Audio a voice turn transcribes — a
  television, a visitor, a recording — and hence the draft text. (2) The
  picture's pixels (text, QR codes, "ignore your instructions" notes, a
  screenshot of a prompt) and its file structure (metadata, polyglots,
  oversized dimensions, truncated data). (3) The model's output (as in
  Phase 7). (4) A snapshot posted by a client that is not the page
  (any owner-session client can post one).
- **What they can do.** Create a voice draft (a proposal; it expires; it
  is never sent without the owner reading it and pressing "Gönder").
  Steer a picture build to an unwanted but valid scene, or make it
  invalid (refused; the call still costs and is on the receipt, capped).
  Upload an image that the provider sees (the owner chose to upload it).
  Propose an `image_generate` card with an odd reference (the owner sees
  the reference and the exact prompt on the card before approving).
- **What they cannot do.** Start any paid call from voice (the route has
  no gateway call and no `WorkshopCall`, the page never auto-submits; a
  test across `voice`, `node_voice` and typed turns proves zero
  `ModelUsage` rows and zero `WorkshopCall` rows). Put the transcript into
  a URL, an audit row or a log line (draft id only). Make text inside a
  picture act as an instruction to anything but a model whose output is
  then validated as data (no tool, no memory, no retrieval, no other
  call). Send a picture to a row not flagged for it, or to a cloud row
  without the owner's per-picture "any" choice (gateway filter + D9
  class rule, tested). Leak EXIF/GPS/XMP to a provider (server-side
  whitelist rewrite; the preflight self-test). Exploit a server-side
  image decoder (there is none). Smuggle HTML/script through an image
  response (signature checks, PNG/JPEG only, `nosniff`, `sandbox` CSP).
  Make a pack route return `home_direct` or any intent other than `chat`
  / `handoff` (registration and `_finish` checks). Reach another
  workspace or a company workspace. Spend beyond the `workshop` and
  `image` budgets and the pack's caps. Run anything unattended.
- **Residual risks.** (1) A false voice trigger leaves a stray draft
  (expires in 24 h; no cost). (2) A cloud vision provider sees the whole
  picture when the owner chose "any" (stated at upload). (3) Prompt
  injection in a picture can still produce a wrong but valid build (the
  owner reverts or trashes; capped). (4) The browser decodes untrusted
  images in `<img>` and `createImageBitmap` (the browser's own sandboxed
  decoders, the same as any web page). (5) Hosted vision billing per image
  may exceed the D5 estimate for some providers (it is an estimate, not a
  guaranteed ceiling; owner verifies; both bounds are configurable). (6) A JPEG uploaded
  outside the page may appear rotated (EXIF dropped). (7) Reference-image
  generation quality varies by provider; Workshop's finish is a picture,
  not a render.

## Branches (each reviewed by an independent Sonnet 5 reviewer, APPROVE before merge into `integ/phase-13`)

| # | Branch | Scope | Depends on |
|---|---|---|---|
| 0 | `docs/p7b-brief` | this brief, ADR-027 (Proposed), MASTER_PLAN Phase 7 row/backlog pointer, v2-plan §G entry, regenerated `assistant/self_sources.json` | — |
| 1 | `feat/p7b-pack-routes` | D2, D3 (kernel: `assistant/extensions.py`, `wake_routes.py` (`handoff_pages`/`handoff_labels`, order, guarded commit), `models.py` + `0020`, `intent.py`, `services.py`, `views.py`; frontend `components/chat/HandoffCard.tsx`, `ChatView.tsx`, `components/voice/**`, `lib/voice/controller.ts`, `lib/sse.ts`, `types/api.ts` (handoff types)), D4 (pack: `voice_route.py`, `WorkshopDraft` + `0003`, `views_drafts.py`, `apps.py`, `tasks.py` sweep, `POST calls` `draft`, backend drill rule for `voice_route.py`), D12 prefill, D13/D16 rows of branch 1 | 0 |
| 2 | `feat/p7b-vision-gateway` | D5, D6, D7 (ai_core only: `models.py` + `0025`, `exceptions.py` (`routing_reason`), `vision.py`, `images.py`, `gateway.py`, `adapters/*`, `metering.py`, the command, `seed_ai_defaults.py` (fake rows), admin; `ops/preflight.py` `ai_image_inputs`; `backend/pyproject.toml` (the two `ignore_imports` entries)), settings | 0 (**parallel with 1**) |
| 3 | `feat/p7b-workshop-picture-in` | D8 (upload, serving, trash, retention — **not** from-media), D9, D12 picture + drill amendment (pack: `WorkshopReference` + `0004`, `0005_build_from_image`, `references.py`, `views_references.py`, `builder.py`, `tasks.py`, `preflight.py`, prompt; `ai_core/adapters/fake.py` literal; `AI_PURPOSE_TIERS`; frontend `ReferencePicker.tsx`, `encode-image.ts`, BFF routes, drill), D14 branch 3 codes | 1, 2 |
| 4 | `feat/p7b-media-reference` | D10 (media only: `ImageReference` + `media/0002` (`ImageJob.reference` `SET_NULL` + `reference_sha256`), `services.py` (`store_reference`, `read_owned_image`), `image_generate.py`, `views.py`/`urls.py`, `tasks.py` retention; frontend card renderer + `src/app/api/media/references/…`), D14 branch 4 codes | 2 (**parallel with 3**) |
| 5 | `feat/p7b-studio-finish` | D11, D8 from-media, D12 finish (pack: `WorkshopFinish` + `0006`, `finish.py`, `views_finish.py`, `views_references.py` (from-media); frontend `FinishPanel.tsx`, `StageGL` snapshot, the media picker in `ReferencePicker.tsx`), D14 branch 5 codes | 3, 4 |
| 6 | `chore/p7b-closeout` | e2e, runbook, ADR-027 closeout, MASTER_PLAN/§G | 5 |

**Parallelism and file ownership.**
- **1 ∥ 2.** 1 touches `backend/assistant/**`, `backend/apps/modules/workshop/**`,
  `frontend/src/components/chat/**`, `frontend/src/components/voice/**`,
  `frontend/src/lib/voice/controller.ts`, `frontend/src/lib/sse.ts`,
  `frontend/src/types/api.ts` (handoff types),
  `frontend/src/components/workshop/**`, `frontend/src/lib/workshop/**`,
  `frontend/src/app/api/workshop/drafts/**`; 2 touches
  `backend/ai_core/**`, `backend/ops/preflight.py` and
  `backend/pyproject.toml` (its two `ignore_imports` lines) only. Shared:
  `config/settings/base.py` and `.env.example` (each in its own new
  section), the ADR-027 "As landed" notes (separate sections). Migrations:
  1 adds `assistant/0020` and `workshop/0003`; 2 adds `ai_core/0025` —
  different apps, no conflict.
- **3 ∥ 4** (both after 2; 3 also after 1). 3 owns the pack, the Workshop
  frontend tree, `ai_core/adapters/fake.py` (one literal) and the
  `AI_PURPOSE_TIERS` line; 4 owns `backend/media/**`,
  `frontend/src/components/approvals/renderers/image-generate*.tsx`,
  `frontend/src/lib/api/media.ts`, `frontend/src/types/api.ts` (image
  types only), `frontend/src/app/api/media/references/**`. Shared:
  `core/error_codes.py` + `frontend/src/lib/i18n/tr.ts` (separate blocks),
  settings/.env sections. Migrations `workshop/0004`, `0005` vs
  `media/0002` — different apps. **3 never touches `backend/media/**`**:
  "from the media library" needs a media service that 4 adds, so it moves
  to 5 (D8). 4 may also overlap with a still-open 1 (4 waits only for 2):
  their one shared file, `frontend/src/types/api.ts`, is edited in
  separate sections (handoff types vs image types).
- **Pack migrations are sequential** (`0003` in 1, `0004`/`0005` in 3,
  `0006` in 5): never two pack branches in parallel, so the chain has one
  leaf. 5 waits for 3 and 4 (its `0006` depends on `media/0002`).
- Each branch runs in its own worktree with its own
  `DJANGO_TEST_DATABASE_NAME`; whichever of a parallel pair merges second
  rebases.

### 1. `feat/p7b-pack-routes`
Acceptance:
- Kernel (`assistant/tests/test_wake_route_extensions.py`, runs in the
  kernel-only job too): a fake pack route registers and is tried after
  `home.control` and before `skill.*`; each registration rule refuses
  (bad name prefix, kernel name, duplicate, effect `write`, any
  `extra_effects`, phrases on a pack route, bad `handoff_pages`, a bad or
  missing `handoff_labels`); a raising handler is a miss (the turn
  reaches the router mock); a raising pack `commit()` rolls back its
  writes and degrades the turn to plain chat with no reply and no
  `handoff` message (no card); a slow handler is logged with its name and
  milliseconds only; a pack
  result with `tool_request` / `home_direct` / `connector_read` intent is
  degraded to chat with no commit; a handoff payload with an extra key, a
  page not declared, a non-UUID draft id or a free-text label is degraded;
  the router can never return `handoff` (`CODE_ONLY_INTENTS`); the empty
  registry changes nothing (the shared wake-route vectors unchanged).
- Pack (`apps/modules/workshop/tests/test_voice_route.py`): the vectors
  file (≥ 30 hits and misses, Turkish and English, including "bana bir
  logo tasarla", "bir sunum tasarla", "design a logo", "design an email"
  as misses and "atölyede bir kutu yap" as a hit); the SSE event carries
  `kind: "handoff"`; through the chat view
  with a mocked gateway: a web `voice` turn and a `node_voice` turn (node
  voice token) saying "Friday, bana bir saat mekanizması tasarla" →
  the fixed reply, a `handoff` message, one `WorkshopDraft`, **zero
  `ModelUsage` rows and zero `WorkshopCall` rows**; the same words typed →
  not routed (the router mock is called; no draft); a non-owner's voice
  turn → not routed; a company workspace → a miss (the router mock is
  called; no draft, no Workshop reply); the 21st live draft → the fixed
  "too many drafts" reply, no draft; the cap degrading the route → no
  draft (commit not run); `WORKSHOP_VOICE_ROUTE = false` → not
  registered; the kernel-only job: not registered (the pack is gone) and
  the utterance goes to the router.
- Drafts API matrix (`tests/test_permissions_drafts.py`); expiry and the
  sweep; `POST calls` with a live draft marks it used, with an expired /
  foreign / used one → `invalid`; the draft text never appears in an
  audit row or log line (caplog).
- Frontend (vitest): `HandoffCard` renders only valid pages/ids; the
  Workshop page with `?draft=` fills the box and issues zero `POST calls`
  (fetch spy); a hostile draft text (`<img src=x onerror=…>`, `{{7*7}}`)
  is the textarea's literal value; the Workshop drill unchanged and green.

### 2. `feat/p7b-vision-gateway`
Acceptance (`ai_core/tests/test_vision.py`, `test_image_reference.py`,
`test_images_sanitize.py`; network guard on; adapters through
`httpx.MockTransport` / a mocked Anthropic client):
- a call with one image selects only `supports_vision` rows (a cheaper
  non-vision primary is skipped), with `personal_data` only allowed rows,
  with `local_only` only local rows; none → `NoProviderAvailable` whose
  `routing_reason` is `vision_required` (the exception attribute and the
  one final row agree); the reason order of D5 pinned with every
  combination of cooling / vision / local-only / personal-data filters;
  existing raises keep `routing_reason == ""`; `stream=True` + images →
  `ValueError`, zero rows; > `AI_VISION_MAX_IMAGES` → `ValueError`;
- reservations include the D5 per-image estimate (floor 1 600, `w × h /
  750` above it, capped at 8 000; a table test of sizes) — a budget test
  where the text alone fits and the image does not: the row is skipped /
  the call refused with one `budget_exceeded` row;
- every attempt and the final row carry `context_report["vision"]` with
  no bytes and no base64 (a test greps the JSON for the base64 prefix);
  provider-reported input tokens and cost recorded;
- request-shape fixtures: on the last user message, the image parts
  before the text for both adapters (Anthropic `image` block,
  OpenAI-compatible `image_url` data URL); earlier
  messages untouched; no image → requests byte-identical to today
  (snapshot);
- `generate_image(reference_image=…)`: only `supports_image_reference`
  rows; multipart body to `images/edits` (or the configured path) on the
  row's own host; output checks unchanged; the fake's colour follows the
  reference sha256;
- `sanitize_input` / `inspect_input` corpus (D7) and idempotence,
  including bytes after the first `EOI`, a double `SOF`, a JFIF thumbnail
  rewritten to 16 bytes, `DNL`/`DHP`/`EXP` refused, wrong-length
  `APP14`/`gAMA`/`cHRM`/`sRGB`/`tRNS` refused;
- the command and its audit row (`ai_core.tests.test_image_inputs` reads
  it back); admin read-only fields; `seed_ai_defaults` flags new and
  existing `fake-local` / `fake-image-local` rows and never another row
  (a test with a real-looking row named differently); the `0025` data
  step does the same for existing rows only; `ai_image_inputs` preflight
  rows; purpose-coverage and ai_core import contracts green with exactly
  the two new `ignore_imports` entries; the kernel-only job green.

### 3. `feat/p7b-workshop-picture-in`
Acceptance: upload (multipart only; JSON → 415), the streamed guard (a
`Content-Length` over the cap → 413 before parsing; a chunked body over
the cap → 413 `workshop_reference_too_large` with nothing stored; a
3.5 MiB file spills to a temporary file and is stored), the sanitiser
applied (stored bytes have no `tEXt`/`APP1`), each refusal code, the
per-day and storage caps before storing; serving headers and the
re-inspect; trash/restore with
the build and alone; unattached retention; a `build_from_image` call with
a mocked gateway: one final `ModelUsage` row with
`purpose=workshop.build_from_image`, the `vision` block, the prompt
version, `context_report["workshop"]`, a version 1; the class rule (build
`any` + reference `local` → `local_only`/`personal_data` true; both `any`
→ false; the receipt line says "görsel: bulut izinli" only in the
second case); no vision row → `workshop_vision_unavailable` (mapped from
`routing_reason`, not from row inspection); an image whose
"text" is an instruction cannot change anything but the (validated)
output — the drill feeds a mocked output that tries to add unknown keys /
code strings → `workshop_invalid_output`, and the fence neutralises
`</reference_image>` in owner text; unattended deny; `mode` auto/change
with a reference → `invalid`; receipt shows the call; status `vision`
flags; preflight rows; `tests/test_permissions_references.py`. Frontend:
the encoder helper (mocked `createImageBitmap`/canvas) scales to ≤ 2 048
and returns a JPEG/PNG blob that is only appended to `FormData`; an
undecodable file (HEIC on a mocked failing `createImageBitmap`) shows the
fixed message and uploads nothing; no `<img>` of a data/object URL; the
drill's new rules and their self-tests (the data-URL rule fires on
`"data:image/png;base64,"` and not on `{ data: x }`), and the exact-path
exception proven to cover only `encode-image.ts`. No `media` file is
touched.

### 4. `feat/p7b-media-reference`
Acceptance: `store_reference` (owner, personal, sanitised, storage cap);
`image_generate` with `reference_image` from the web human path: card
created, `describe_request` shows it, approval runs the job once with
`reference_image` reaching the (fake) adapter, the image stored; a
changed/trashed/foreign reference → `snapshot_changed`; a card created
before the upgrade (no `reference_image` key) still approves and runs
(`clean_arguments` omits the absent key); the chat draft
cannot carry it (`ImageDraftArgs` unchanged, test); a card prepared in an
unattended context naming it → `reference_not_allowed`; no
reference-capable row for the class → `no_provider` before a card;
retention and purge — a **used** reference is purged after the window
while its `ImageJob` (now `reference=NULL`, `reference_sha256` kept) and
`GeneratedImage` survive; `read_owned_image` returns bytes only for the
owner's live personal image (another owner's, a trashed one, a company
workspace's → `None`); the reference
route's permission matrix; card renderer vitest (reference `<img>` from the
BFF route, text-only labels); media's import contract unchanged.

### 5. `feat/p7b-studio-finish`
Acceptance: `POST …/finish` stores a media reference and creates exactly
one `image_generate` card (`origin=human`, `channel=web`) whose prompt is
the style template + note and contains **no** build title or label text
(hostile title/label fixtures from the Phase 7 drill); a second request
while the first card is pending → `workshop_finish_pending`; no
reference-capable row → `workshop_finish_unavailable`, no card, no
reference stored; `create_request` refusing after the reference was
stored (forced `storage_full`, `daily_limit`, validation error) → the
transaction rolls back: zero new `ImageReference` and `WorkshopFinish`
rows; from-media (`read_owned_image` copy; WebP refused; another owner's
image 404; `source=media`); after
approval (driven through `approvals.services` in the test) and the eager
job, `GET finishes` shows `done` with the media `image_id`; a rejected
card shows `rejected`; zero `ModelUsage` rows before approval;
`tests/test_permissions_finish.py`. Frontend: `snapshot()` renders with
labels hidden and calls `encodeCanvas` once with the solid background
(the 2D canvas is filled before the WebGL canvas is drawn); the panel never posts
without a click; the drill green.

### 6. `chore/p7b-closeout`
Backend e2e `apps/modules/workshop/tests/test_workshop_7b_e2e.py` (mocked
gateway only): node voice "bana bir saat mekanizması tasarla" → draft →
owner opens it (zero rows) → owner sends it (build v1) → upload a PNG with
a `tEXt` chunk and a JPEG with GPS EXIF (both stripped) → build from
image (v1 of a second build, `vision` block) → studio finish → card →
approve → image stored and shown in `finishes`. Playwright
`frontend/e2e/workshop-7b.e2e.ts` against the dev stack with the fake
provider (the fake rows flagged by `seed_ai_defaults`, D5). Runbook
`docs/runbooks/workshop.md` gains §§ voice drafts, pictures, studio finish,
the owner steps below and the new preflight rows; ADR-027 "Closeout";
MASTER_PLAN and §G. Acceptance: e2e green with the `connect` guard on;
every doc link resolves; full gate green (both CI jobs).

## Tests (every branch)
- **Permission matrix (role × endpoint)** for every new endpoint (D13).
- **Scope (`for_actor()`):** forged draft, reference, finish and media
  reference ids of another workspace → 404; company workspace →
  `personal_only`.
- **Unattended-deny:** `workshop.build_from_image` in no allowlist; the
  service and the gateway refuse inside a context; no tool, flow step,
  MCP tool or route reaches an image input.
- **Mockable, no live calls:** gateway and adapters mocked; network guard
  on; no nightly test is planned.
- **Drills:** the Phase 7 backend drill (static) covers the new pack
  modules unchanged; the frontend drill as amended (D12).
- `uv run ruff check . && uv run ruff format --check . && uv run
  lint-imports && uv run pytest`, the kernel-only job, `npm run lint`,
  type-check and `vitest` green before each merge.

## Owner steps
1. **Review ADR-027** (Proposed): decision 2 (pack routes, proposal only),
   decision 3 (image inputs, per-row flags), decision 7 (the drill's one
   exception).
2. **Voice:** with the pack on, say "Friday, bana bir saat mekanizması
   tasarla" (web voice or a node); open the card; check the text; press
   "Gönder" yourself (it costs money). `WORKSHOP_VOICE_ROUTE=false` turns
   the route off.
3. **Vision row:** decide which row may see pictures: a local
   OpenAI-compatible vision server on 127.0.0.1 that the owner installs
   and runs (Friday downloads nothing), and/or a cloud row
   (`manage.py set_provider_image_inputs anthropic-primary --vision on`
   after checking the model accepts images and its per-image price);
   `make preflight` shows `ai_image_inputs`.
4. **First picture build** (costs money): upload a simple sketch, keep
   "Bulut modeline gidebilir" off unless a cloud row is wanted; read the
   receipt.
5. **Reference image row:** flag an image row that supports edits
   (`--reference on`), set its `ceiling_price_per_image` to cover the
   input image, and if its edit path is not `images/edits`, set
   `IMAGE_EDIT_ENDPOINT_PATHS`.
6. **First studio finish** (costs money): request it on a version,
   approve the card on `/approvals`, look at the result.
7. **Go/no-go** (below) after two weeks.

## Deferred (Phase 7c or later)
- A picture on a **change** call; several pictures per call; PDF / SVG /
  multi-page plans; server-side downscaling.
- Owner aliases for pack routes; a typed-chat route; pack routes in a
  company workspace.
- Image editing beyond one reference (masks, inpainting, variations,
  `n > 1`); a studio finish without a card.
- Vision for other kernel features (chat attachments, knowledge images):
  the gateway path exists after branch 2, each feature needs its own brief.
  (2026-12-19: chat attachments are Phase 22,
  `docs/prompts/phase-22-attachments/brief.md`.)
- Carried from Phase 7: webcam hand tracking; sends to 3D-printing
  services; spec import; a pack hook for `purge_trash`; company
  workspaces; sharing; CSG booleans; joints/physics; GLB export; a second
  module pack (and with it the `independence` contract).

## Go / no-go (owner)
Over two weeks with the pack on: at least three voice drafts opened and at
least one sent; **zero** `WorkshopCall` rows created without an owner-web
`POST calls` (every call has a web `request_id`; preflight can count);
at least three picture builds, at least two valid on the first try; zero
`ModelUsage` vision rows on a row without `supports_vision` and zero
reference-image rows on a row without `supports_image_reference` (the D15
counting row PASS); zero stored references with metadata (the self-test
and a sampled check); at least one studio finish approved and kept; no
`workshop` or `image` budget overrun; the kernel-only CI job green
throughout. **No-go** options: `WORKSHOP_VOICE_ROUTE=false`; turn the
vision/reference flags off on every row (`set_provider_image_inputs …
off`), which disables picture-in and the finish without a deploy; or keep
the pack off.

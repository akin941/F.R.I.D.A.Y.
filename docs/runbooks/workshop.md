# Runbook — Workshop, the first module pack (Phase 7 and 7b)

Status: written with `chore/p7-closeout` (2026-12-12), after the four
Phase 7 feature branches merged into `integ/phase-13` (ADR-026, Proposed;
becomes Accepted on the owner's review). It gathers every owner step and
limit of the phase in one place; the design stays where it was written.
**Phase 7b** (voice drafts, pictures, the studio finish) was added with
`chore/p7b-closeout` (2026-12-13), after the five 7b branches merged into
`integ/phase-13` (ADR-027, Proposed): §1 lists the branches, §12 holds
everything else of 7b (owner steps, settings, preflight rows, error codes,
go/no-go, test evidence).

**The first real build costs money — it is an owner step.** The
implementing agents made no real model call: every Workshop call in the
tests went through the real `InferenceGateway` to a mocked adapter
(`backend/apps/modules/workshop/tests/builder_helpers.py`) or, in the
browser e2e, to the FakeAdapter (`AI_FAKE_PROVIDER=true`), with the
suite's non-loopback `connect` guard on. No agent enabled the pack on the
owner's stack, set a price, or ran a build against a real provider.

Workshop is a **sketching tool, not CAD**: a model can return a plausible
but mechanically wrong design (gear ratios, clearances, tolerances). The
STL is a concatenation of solids, not a boolean union.

Sources: `docs/prompts/phase-7-workshop/brief.md` (D1–D14, owner steps,
go/no-go), `docs/adr/ADR-026-workshop-module-pack.md` (decisions 1–10,
their "As landed" notes, "Closeout"); for 7b
`docs/prompts/phase-7b-workshop-followups/brief.md` (D1–D17) and
`docs/adr/ADR-027-workshop-voice-vision-finish.md` (decisions 1–8, "As
landed", "Closeout").

Contents: 1 what changed · 2 owner steps · 3 settings and caps ·
4 reading the receipt · 5 exporting to a slicer · 6 limits ·
7 preflight rows · 8 error codes · 9 go/no-go · 10 residual risks ·
11 test evidence · 12 Phase 7b (voice drafts, pictures, studio finish).

## 1. What changed (one paragraph per branch)

- **Brief** (`docs/p7-brief`, merge `b7c4f210`). The brief and ADR-026
  (Proposed).
- **The pack** (`feat/p7-workshop-pack`, `85c2f74e`, merge `084ae878`).
  `backend/apps/modules/workshop/` (app label `workshop`), installed only
  when `WORKSHOP_ENABLED=true`; import-linter contracts so no kernel app
  imports `apps.modules`, and a CI job (`backend-kernel-only`, locally
  `make test-kernel-only`) that deletes `backend/apps` and runs the kernel
  suite. Models `WorkshopBuild`, `WorkshopVersion` (immutable),
  `WorkshopCall`; the `friday.workshop/v1` part-stream validator and the
  `friday.workshop.patch/v1` applier (`spec.py`); revert (no model call),
  shelf, trash/restore and retention; the kernel registration point
  `ops.extensions.register_preflight` and the `workshop_pack` row.
- **Geometry** (`feat/p7-workshop-geometry`, `97ec8712`, merge
  `de2ba782`). Pure-Python tessellation (`geometry/`), the mesh endpoint,
  the binary STL and the canonical JSON exports; golden fixtures; rows
  `workshop_validator` and `workshop_geometry`.
- **Builder** (`feat/p7-workshop-builder`, `fbce0e10`, merge `31ad52d0`).
  `workshop.classify` / `workshop.build` / `workshop.change` through the
  gateway (prompt versions seeded by migration `0002`, the `workshop`
  budget row), `POST calls` with the D6 checks, the run task with its
  compare-and-set, the lost-call sweep, the per-build cost receipt.
- **Page** (`feat/p7-workshop-ui`, `139fc2f3`, merge `aa3467c5`).
  `/workshop` ("Atölye"): prompt box, the three.js stage (lazy-loaded),
  part list, version timeline, shelf, receipt, downloads; the nav item
  shows only when the status probe answers 200; the frontend drill.
- **Closeout** (`chore/p7-closeout`). The backend e2e and the Playwright
  e2e; FakeAdapter fixtures for the three purposes; the review follow-ups
  (ADR-026 "Closeout"); this runbook.
- **7b brief** (`docs/p7b-brief`, merge `40845ec0`). The 7b brief and
  ADR-027 (Proposed).
- **7b pack routes** (`feat/p7b-pack-routes`, merge `9e1cfedb`).
  `assistant/extensions.py` (pack-contributed wake routes, proposal only),
  the `handoff` intent and "Atölyede aç" card, the `workshop.design` voice
  route and `WorkshopDraft` (§12.1).
- **7b vision gateway** (`feat/p7b-vision-gateway`, `01eac651`, merge
  `43b42915`). Per-row `supports_vision` / `supports_image_reference`, the
  gateway's image inputs, the stdlib input sanitiser
  (`ai_core.images.sanitize_input`), `set_provider_image_inputs`, the
  `ai_image_inputs` preflight row.
- **7b media reference** (`feat/p7b-media-reference`, merge `40c17bae`).
  `media.ImageReference`: an `image_generate` card may carry one reference
  picture; retention `IMAGE_REFERENCE_RETENTION_DAYS`.
- **7b picture-in** (`feat/p7b-workshop-picture-in`, merge `3284e1ee`).
  `WorkshopReference`, "Görsel ekle", `workshop.build_from_image` (§6.1,
  §12.2).
- **7b studio finish** (`feat/p7b-studio-finish`, `0e431a42`, merge
  `1f13a2d0`). "Stüdyo fotoğrafı" on a version and "Görseller'den seç"
  (§12.3).
- **7b closeout** (`chore/p7b-closeout`). The backend and Playwright e2e,
  the review follow-ups, two bugs the browser e2e found (ADR-027
  "Closeout"), §12 of this runbook.

## 2. Owner steps

### 2.1 Review ADR-026

Especially decision 3 (declarative builds instead of a sandboxed iframe:
the model's output is data that a strict validator accepts or refuses,
never code) and decision 2 (off by default). The ADR becomes Accepted on
your review.

### 2.2 Enable (and disable)

1. In `deploy/docker/.env` set `WORKSHOP_ENABLED=true`.
2. `make migrate` (creates the three tables, the three prompt templates
   with their version 1 and the `workshop` `AIBudget` row).
3. Restart web, worker and beat (`make up` rebuilds and restarts them).
4. `make preflight`: `workshop_pack`, `workshop_beat`,
   `workshop_validator`, `workshop_geometry` and `workshop_calls` PASS
   (§7). Reload the browser: "Atölye" appears in the nav.

**Disable:** set `WORKSHOP_ENABLED=false` and restart. The URLs are no
longer mounted (`/api/v1/workshop/*` answers 404, the page says "Atölye bu
kurulumda kapalı.", the nav item disappears) and no Workshop task runs.
The tables and rows stay; enabling again brings everything back. There is
no "disabled" error code by design — the 404 is the signal.

A deleted prompt template or budget row is re-created (never edited) by
`docker compose … exec web uv run python manage.py workshop_seed`.

### 2.3 Check the caps

The defaults (§3): 1.50 USD per build, 3 USD per day, 15 USD per month,
60 calls per day. Check `.env` and the `workshop` row in the admin
(**AI budgets**: daily 3, monthly 15, session 1.50). The daily bound you
actually meet is the **lower** of `WORKSHOP_DAILY_CAP_USD` (per workspace)
and `AI_BUDGET_WORKSHOP_DAILY_USD` (installation-wide). Preflight WARNs if
no provider the gateway would pick for `workshop.build` / `workshop.change`
fits one call's worst case into the build cap (e.g. only a 15 / 75 USD
placeholder row): set the provider's real prices or raise the cap.

### 2.4 The first real build (costs money)

On `/workshop`, with a simple request, e.g. "iki dişlili basit bir saat
mekanizması", **Otomatik**, then **Gönder**. Then one change (e.g.
"dişliyi çelik yap") and one revert ("Sürüm 1'e dön"). Read the receipt
(§4) and note the build's total — the go/no-go asks for your comfort
figure. "Yalnızca yerel model" keeps a build's text on this machine
(local providers only); off, the text may go to a cloud provider.

### 2.5 Slicer check

Download one version's STL ("STL (dilimleyici için)") and open it in your
slicer (§5). Note whether it accepts the file and any warning it shows.

### 2.6 Go/no-go

After two weeks of use (§9).

## 3. Settings and caps (root `.env.example`, safe defaults)

| Setting | Default | Hard range | Meaning |
|---|---|---|---|
| `WORKSHOP_ENABLED` | `false` | — | installs the pack (restart needed) |
| `WORKSHOP_BUILD_CAP_USD` | 1.50 | 0.01–10 | a build's receipt ceiling; also the `workshop` budget's session window |
| `WORKSHOP_DAILY_CAP_USD` | 3.00 | 0.01–50 | a workspace's daily Workshop spend |
| `WORKSHOP_CALLS_PER_DAY` | 60 | 1–500 | a workspace's daily Workshop calls (an `auto` request on an open build is **two** calls: classify + its follow-up) |
| `AI_BUDGET_WORKSHOP_MONTHLY_USD` | 15 | — | the `workshop` budget row's monthly window (installation-wide) |
| `AI_BUDGET_WORKSHOP_DAILY_USD` | 3 | — | its daily window (installation-wide) |
| `WORKSHOP_MAX_PARTS` | 120 | 1–500 | parts per spec |
| `WORKSHOP_MAX_DEPTH` | 8 | — | parent-chain depth (a top-level part is 0) |
| `WORKSHOP_MAX_TRIANGLES` | 150 000 | 1 000–500 000 | triangles per spec (the validator's own count) |
| `WORKSHOP_MAX_SPEC_BYTES` / `WORKSHOP_MAX_OUTPUT_BYTES` | 65 536 / 98 304 | — | a stored spec / a model answer |
| `WORKSHOP_MAX_LABEL_CHARS` | 60 | — | a label's text |
| `WORKSHOP_MAX_PATCH_OPS` | 50 | — | ops per change |
| `WORKSHOP_MAX_PROMPT_CHARS` | 2 000 | 100–8 000 | the instruction (after invisible characters are stripped) |
| `WORKSHOP_MAX_VERSIONS_PER_BUILD` | 200 | — | versions per build |
| `WORKSHOP_CALL_TIMEOUT_S` | 300 | 120–900 | a running call older than this is `workshop_call_lost` |
| `WORKSHOP_UNSAVED_RETENTION_DAYS` | 14 | — | an unshelved build unused this long moves to the trash |

Trashed builds are purged after `TRASH_RETENTION_DAYS` (the kernel's) by
the pack's own daily `workshop.tasks.retention`. A value outside its hard
range stops the process at start-up.

In the Docker Compose stack only `WORKSHOP_ENABLED` and the five caps above
it (`WORKSHOP_BUILD_CAP_USD` … `AI_BUDGET_WORKSHOP_DAILY_USD`) are forwarded
from `deploy/docker/.env` (`deploy/docker/compose.yml`, `&backend_env`),
plus Phase 7b's settings (§12.5 lists which). The validator limits and
the remaining settings keep their defaults there; setting them in
`deploy/docker/.env` has no effect unless they are added to
`&backend_env` too.

## 4. Reading the receipt

"Maliyet makbuzu" lists **every** `ModelUsage` row of the build — retries,
fallbacks, refusals, invalid outputs and lost calls included — grouped per
call and, inside a call, per provider:

- per call: kind (Sınıflandırma / Yapım / Değişiklik), status, the D8 code
  of a failure, the prompt version, attempts, input/output tokens, the
  **total** latency of its attempts ("toplam … ms") and the estimated cost;
- per provider line: attempts, tokens, latency, cost and the error types
  of failed attempts (e.g. `timeout`, `rate_limit`);
- the build total against the build cap, today's workspace total against
  the effective daily cap, and "Bugün n / 60 istek".

An invalid output still costs money and is on the receipt; that is what
the caps are for. A classify call joins the receipt of the build it led
to. Costs are the gateway's estimates from the provider row's prices
(`estimated_cost`); a row without prices shows 0.

## 5. Exporting to a slicer

- **STL** — binary, millimetres, Z up, every part with its world
  transform baked in, a fixed 80-byte header `Friday Workshop STL v1`,
  `84 + 50 × triangles` bytes; filename `workshop-<8 hex>-v<n>.stl`. Labels
  and animations are not in the file. Overlapping solids are **not**
  merged: most slicers union them on import, some warn about
  intersecting or non-manifold shells — that is expected (§10).
- **JSON** — the canonical stored spec (`friday.workshop/v1`), for your
  records. There is no import (deferred).

Both are plain links to the BFF; nothing is built in the browser.

## 6. Limits (what this phase does not do)

- Phase 7 was text in only; Phase 7b added the voice draft, one picture
  per **new** build and the studio finish (§12). Still deferred: a picture
  on a change call or several pictures per call, PDF/SVG plans, webcam
  hand tracking, sends to print services, spec import, GLB export, CSG
  booleans, joints or physics, sharing (the 7b brief's "Deferred").
- Personal workspace only (a company workspace is refused
  `permission_denied` / `personal_only`); the owner's web session only (no
  PAT, node, voice, agent, flow, tool or MCP path reaches Workshop; an
  unattended context is refused `workshop_unattended_denied`).
- One call in flight per workspace (`workshop_busy`).
- The closed part kinds (box, cylinder, sphere, cone, torus, gear,
  extrusion), the closed palette and the closed animations of D3.
- `purge_trash` (the kernel's) does not see Workshop builds; the pack's
  own retention task purges them (a pack hook is deferred).
- A WebGL-less browser shows the part list without the stage.

### 6.1 Pictures (Phase 7b branch 3)

- "Görsel ekle" starts a **new** build only. The picture is attached to
  that build the moment "Gönder" is accepted, so if the call then fails
  (invalid output, provider error, vision unavailable) the picture stays
  with that build and **a retry from a picture needs a fresh upload**. It
  costs nothing and counts once more toward `WORKSHOP_REFERENCES_PER_DAY`.
  The failed build and its picture go to the trash together.
- "Görseli çıkar" before sending moves the uploaded picture to the trash
  (`POST references/<id>/trash`), so it stops sitting in the list. It
  still counts toward the day's uploads and the storage cap until it is
  purged (`TRASH_RETENTION_DAYS`).
- A picture is local-only unless both the build and the picture's own
  "Bu görsel bulut modeline gidebilir" switch allow the cloud; only then
  does the receipt show "görsel: bulut izinli".

## 7. Preflight rows

All read-only; none makes a network or model call. With the pack off
there is no Workshop row (nothing is registered), which is correct.

| Row | PASS | WARN / FAIL |
|---|---|---|
| `workshop_pack` | pack installed; the three prompt templates with active versions; the `workshop` budget active; purposes tiered; caps in range; a gateway candidate fits the build cap | FAIL: a prompt template or its active version is missing (`manage.py workshop_seed`); WARN: the budget row is gone or inactive ("only the pack's own caps hold"), or no candidate fits one call into the build cap (§2.3; the skipped candidates are listed) |
| `workshop_beat` | `workshop.tasks.retention` and `workshop.tasks.sweep_calls` on the worker beat | FAIL: either is missing (restart beat) |
| `workshop_validator` | the golden spec passes with its triangle count; a NaN and a cycle fixture are refused | FAIL: any of these differs |
| `workshop_geometry` | the golden mesh, STL size and header | FAIL: any differs |
| `workshop_calls` | no call over its timeout | WARN: a running call is older than `WORKSHOP_CALL_TIMEOUT_S` (the minute sweep should have failed it: check the worker and beat) |

## 8. Error codes

Shown in Turkish on the page (`tr.ts`); the call's `error_code`:

| Code | Meaning / fix |
|---|---|
| `workshop_invalid_output` | the model's answer was not a valid spec or patch (the reason — `parse`, `schema`, `range`, `cycle`, `triangles`, … — is shown); nothing was stored; try again or rephrase |
| `workshop_no_change` | the change (or a revert) produced the current version again |
| `workshop_stale_base` | another tab moved the build on; reopen and try again |
| `workshop_version_limit` | the build has `WORKSHOP_MAX_VERSIONS_PER_BUILD` versions; start a new build |
| `workshop_busy` | a call is already in flight in this workspace |
| `workshop_classify_failed` | `Otomatik` could not tell a new build from a change; choose one |
| `workshop_build_cap` | the build's receipt reached `WORKSHOP_BUILD_CAP_USD`; start a new build or raise the cap |
| `workshop_call_over_cap` | this call's worst case does not fit the build's remaining cap |
| `workshop_daily_cap` | today's spend, call count or the `workshop` budget's daily window is spent |
| `workshop_budget_exceeded` | another budget window (the monthly one, or another budget) refused |
| `workshop_prompt_too_long` | the instruction is over `WORKSHOP_MAX_PROMPT_CHARS` |
| `workshop_unattended_denied` | an unattended context tried to start a call (never the owner's click) |
| `workshop_provider_unavailable` | no provider can serve the call (local only with no local row, all cooling down, no prompt) |
| `workshop_provider_error` | the provider failed after the gateway's own retries/fallbacks |
| `workshop_call_lost` | the worker was lost; the call is never run again — send again |

`personal_only` (a company workspace) and the plain 404s (another
workspace's or a trashed build) are the kernel's.

## 9. Go / no-go (owner)

Over **two weeks** on your install with the pack enabled:

1. At least five builds, at least three of them changed two or more times.
2. At least 80 % of `workshop.build` / `workshop.change` calls produce a
   valid spec on the first try (the `WorkshopCall` statuses).
3. Zero invalid output ever rendered (drill green; no bug report).
4. Zero `workshop.*` `ModelUsage` rows without a matching owner-web
   `WorkshopCall`.
5. No cap or budget overrun (`ai_budget_overrun` clean for the `workshop`
   row).
6. The median build receipt at or below your comfort figure (§2.4).
7. At least one exported STL accepted by your slicer (§2.5).
8. The kernel-only CI job green throughout; `workshop_pack` PASS in
   `make preflight`.

| Period | Builds / changed ≥ 2× | Valid first try | Invalid rendered | Orphan `workshop.*` usage rows | Overruns | Median receipt / comfort figure | STL accepted | Kernel-only CI / preflight | Result |
|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | |

**No-go** options: keep the pack off (one setting), or re-scope 7b before
continuing.

## 10. Residual risks (ADR-026, Consequences)

- **Money:** a determined owner (or a pasted text) can still spend up to
  the caps on invalid outputs; the receipt makes it visible.
- **Heavy but valid scenes** up to the triangle cap can be slow on a weak
  GPU (pixel ratio capped at 2, rendering on demand).
- **Not a manifold union:** overlapping solids in the STL; some slicers
  warn (§5).
- **Prompt egress:** the instruction (and, on a change, the current spec)
  goes to the configured provider — a cloud one unless "Yalnızca yerel
  model" is on for the build. No other personal data is sent.
- **Mechanically wrong designs** (§ top): sketching, not CAD.
- **Counting:** an `auto` request on an open build is two `WorkshopCall`
  rows (classify + follow-up) and counts twice toward
  `WORKSHOP_CALLS_PER_DAY`.

## 11. Test evidence (no network, no real model)

- `backend/apps/modules/workshop/tests/test_workshop_e2e.py` (mocked
  gateway adapter, the `connect` guard on, Celery eager, the after-commit
  dispatch executed): the owner types → `auto` with no open build skips
  classify → build (v1) → change (v2) → an invalid change (a cycle: no v3,
  the call `invalid_output` on the receipt, the receipt total the sum of
  the three calls) → revert to v1 (v3, zero `ModelUsage` rows added) →
  save to the shelf → reopen (version, mesh: zero rows) → STL (`84 + 50 ×
  n` bytes) and JSON (equal to v1's spec) exports → trash (404) → restore;
  and a second build that spends its cap, after which a change is `429
  workshop_build_cap` with no adapter call while the first build still
  changes.
- `frontend/e2e/workshop.e2e.ts` (Playwright, the dev stack with
  `AI_FAKE_PROVIDER=true` and `WORKSHOP_ENABLED=true`; skips with a message
  when the pack is off): build → `auto` classified as a change → revert →
  shelf → STL/JSON downloads through the BFF → trash → restore; every
  browser request on the app's own origin. **Run at closeout** against an
  isolated backend (its own database on the compose Postgres, `runserver`
  on :8011, `CELERY_TASK_ALWAYS_EAGER=true`) and `next dev` on :3001: 1
  passed (twice in a row, 12.6–14.8 s). CI's `e2e` job now sets
  `WORKSHOP_ENABLED=true`. Owner command against the running stack once
  the pack is on and the stack uses the fake provider:
  `cd frontend && E2E_MANAGE_CMD="docker compose -f ../deploy/docker/compose.yml exec -T web uv run python manage.py" npx playwright test e2e/workshop.e2e.ts`.
- `backend/apps/modules/workshop/tests/test_fake_fixtures.py`: the
  FakeAdapter's Workshop answers pass the pack's own validator (drift
  guard).
- Closeout follow-ups: `test_builder.py` (receipt query count constant in
  the number of calls; latency summed), `test_builder_caps.py` (invisible
  format characters stripped), `test_geometry.py` (ear-clip relative
  epsilon at 1 mm–1 km; the most-convex-vertex fallback keeps `n − 2`);
  frontend `WorkshopView.test.tsx` (a permanent 4xx stops the poll),
  `probe.test.tsx` (a transient failure is retried; a 404 is not),
  `mesh.test.ts` (an index buffer of the wrong length is skipped before it
  is decoded).
- **Build and bundle:** `npm run build` green; `npm run check:hud-bundle`:
  "ok -- 2 three.js chunk(s), reachable from /(shell)/hud/page,
  /(shell)/workshop/page only (lazily), 251 routes checked".
- **Accessibility pass on `/workshop`** (closeout, a build open, the
  stage rendered): axe-core 4 (`wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`,
  `wcag22aa`) in light and dark — **0 violations** each (29 rule groups
  passed). Keyboard: every control is reachable by Tab in reading order
  (shelf tabs and rows, header actions, stage controls, the focusable
  stage, both downloads, each part-list row, the prompt, the mode radios,
  the local-only switch, send) with a visible focus ring. Labels: the
  prompt textarea has a `<label>`, the counter is its `aria-describedby`,
  the mode radios and the switch are labelled, every icon is
  `aria-hidden`, the downloads and revert buttons carry version-specific
  `aria-label`s. Live regions: call outcomes (`role=status`), the receipt
  total, failures as `role=alert`. The stage's label overlay is
  `aria-hidden` on purpose: the same labels are in the part list (the
  stage's text equivalent, and the stage's own `aria-label` says so), so a
  screen reader reads them once. Contrast: the shared design tokens (axe's
  `color-contrast` passed in both schemes).
- Per branch: `test_spec.py`, `test_patch.py`, `test_services.py`,
  `test_permissions_*.py`, `test_drill*.py`, `test_geometry*.py`,
  `test_builder*.py`, `test_preflight.py`, `test_contracts.py`; frontend
  `WorkshopView.test.tsx`, `drill.test.tsx`, `mesh.test.ts`,
  `scene.test.ts`, `hud-scan.test.ts`.
- **150 000-triangle timing:** tessellate 0.04 s, STL 0.10 s, total
  0.13 s on the owner's machine (Apple M3) at closeout; a CI figure was
  not measurable from here (the test prints it under `pytest -s`), so the
  owner's-machine figure stands.

## 12. Phase 7b — voice drafts, pictures, studio finish

ADR-027 (Proposed). **Every picture build and every studio finish costs
money — they are owner steps.** No implementing agent made a real model
or image call, flagged a real provider row, or ran the pack on the
owner's stack: the tests use a mocked adapter or the fake rows (which
`seed_ai_defaults` flags `supports_vision` / `supports_image_reference`,
brief D5), with the `connect` guard on.

### 12.1 Voice drafts

- "Friday, bana bir saat mekanizması tasarla" on a **voice** turn of the
  workspace owner (web voice or a node) is matched by the pack's
  `workshop.design` route (a closed word list, no model call): Friday
  answers with a fixed sentence and stores a `WorkshopDraft` with the
  words. On the web the chat shows an "Atölyede aç" card; a node gets the
  sentence only. **Nothing is sent**: no `WorkshopCall`, no model call.
- `/workshop` lists live drafts under "Sesli taslaklar"; "Aç" puts the
  text in the prompt box (mode "Yeni yapı", "Sesli taslak — göndermeden
  önce kontrol et"); only "Gönder" (your click) starts the build. "Kapat"
  hides a draft.
- A draft lives `WORKSHOP_DRAFT_TTL_HOURS` (24); at most
  `WORKSHOP_MAX_LIVE_DRAFTS` (20) live drafts (the 21st request gets a
  fixed "too many drafts" reply). The minute sweep deletes a draft one day
  after it stopped being live. Audits carry the id, source and length —
  never the text.
- Typed turns, non-owner turns and a company workspace are never routed.
  Words that only look similar stay ordinary turns ("bana bir logo
  tasarla", "bana bir parçalı grafik tasarla"; the vectors are in
  `backend/apps/modules/workshop/tests/fixtures/voice_route_vectors.json`).
- **Off switch:** `WORKSHOP_VOICE_ROUTE=false` (restart): the route is not
  registered; `workshop_pack` says `voice route: off`.

### 12.2 Pictures ("Görsel ekle")

- §6.1 holds the rules (new builds only, the retry needs a fresh upload,
  "Görseli çıkar" trashes, the cloud switch). In addition:
- The browser re-encodes the picture (upright, long side ≤ 2048, PNG for
  a PNG, else JPEG) and the server re-writes it with
  `ai_core.images.sanitize_input` (PNG `tEXt`/`iTXt`/`eXIf`…, JPEG
  EXIF/GPS, XMP, ICC, IPTC, comments removed; anything outside the closed
  grammar refused `workshop_reference_invalid`). Only PNG and JPEG.
- A picture build is a `workshop.build_from_image` call: it reaches
  **only** a chat row flagged `supports_vision` (none flagged →
  `workshop_vision_unavailable`, nothing is called). The receipt marks the
  call "görselden" and, when allowed, "görsel: bulut izinli".
- "Görseller'den seç" copies one of your generated images (PNG/JPEG; WebP
  is refused) — no model call; the same daily and storage caps as an
  upload.
- Pictures follow their build into the trash; an unused upload moves to
  the trash after `WORKSHOP_REFERENCE_UNATTACHED_HOURS` (24); trashed ones
  are purged after `TRASH_RETENTION_DAYS`.

### 12.3 Studio finish ("Stüdyo fotoğrafı")

- On an open version: choose the style (studio / miniature), an optional
  note (`WORKSHOP_FINISH_NOTE_MAX_CHARS`, 300), the size and "Bulut modeli
  kullanılabilir". "Stüdyo fotoğrafı iste" takes one 1024 × 1024 snapshot
  of the stage (labels off, on the neutral grey `#8a8f98`) and proposes
  media's ordinary `image_generate` card with that snapshot as its
  reference picture. The button stays disabled until the stage has
  rendered (a WebGL-less browser cannot request a finish).
- **Nothing is generated or charged until you approve the card on
  `/approvals`.** The prompt is Friday's template plus your note — never
  the build's model-written title or labels.
- The finish list shows each request's live state: "Onay bekliyor",
  "Onaylandı, sırada", "Üretiliyor", "Hazır" (the photograph), "Başarısız",
  "Reddedildi", "Süresi doldu", "Kart yok", "Fotoğraf silinmiş" (the job
  succeeded but the image was later purged; its cost stays on the
  receipt) and "Onaylandı, başlamadı" (approved, but no job appeared within
  `WORKSHOP_CALL_TIMEOUT_S`; it no longer blocks a new request). One
  request per build may be in progress (`workshop_finish_pending`).
- Cost is the `image` budget's (media meters it); the receipt lists the
  finishes separately ("Stüdyo fotoğrafları (Görseller bütçesi)"), outside
  the Workshop's own total.
- It needs an image row that takes a reference picture
  (`supports_image_reference`); none for the chosen class →
  `workshop_finish_unavailable`, nothing is stored.

### 12.4 Owner steps (Phase 7b)

1. **Review ADR-027** (Proposed): decision 2 (pack routes, proposal
   only), decision 3 (image inputs, per-row flags), decision 7 (the
   drill's one exception). It becomes Accepted on your review.
2. **Voice:** with the pack on, say "Friday, bana bir saat mekanizması
   tasarla" (web voice or a node); open the card; check the text; press
   "Gönder" yourself (it costs money). `WORKSHOP_VOICE_ROUTE=false` turns
   the route off.
3. **Vision row:** decide which row may see pictures — a local
   OpenAI-compatible vision server on 127.0.0.1 that you install and run
   (Friday downloads nothing), and/or a cloud row (`docker compose -f
   deploy/docker/compose.yml exec web uv run python manage.py
   set_provider_image_inputs anthropic-primary --vision on`, after checking
   that the model accepts images and its per-image price). `make
   preflight` shows `ai_image_inputs`.
4. **First picture build** (costs money): upload a simple sketch, keep
   "Bu görsel bulut modeline gidebilir" off unless a cloud row is wanted;
   read the receipt.
5. **Reference image row:** flag an image row that supports edits
   (`set_provider_image_inputs <row> --reference on`), set its
   `ceiling_price_per_image` to cover the input image, and if its edit
   path is not `images/edits`, set `IMAGE_EDIT_ENDPOINT_PATHS` (a path
   under the row's own `base_url`; a host, `..`, a query, a fragment, a
   backslash or any percent-encoding is refused at boot). See also
   `docs/runbooks/providers-media-images.md`.
6. **First studio finish** (costs money): request it on a version,
   approve the card on `/approvals`, look at the result.
7. **Go/no-go** (§12.8) after two weeks.

### 12.5 Settings (root `.env.example`, safe defaults)

| Setting | Default (range) | Forwarded by compose | Meaning |
|---|---|---|---|
| `WORKSHOP_VOICE_ROUTE` | `true` | yes | registers the voice route (`false` is the rollback) |
| `WORKSHOP_DRAFT_TTL_HOURS` | 24 (1–168) | yes | a draft's life |
| `WORKSHOP_MAX_LIVE_DRAFTS` | 20 (1–100) | yes | live drafts per workspace |
| `ASSISTANT_PACK_ROUTE_SLOW_MS` | 200 (10–5 000) | yes | log threshold for a slow pack route (never interrupts) |
| `WORKSHOP_REFERENCES_PER_DAY` | 30 (1–200) | yes | picture uploads per day |
| `WORKSHOP_REFERENCE_STORAGE_MAX_MB` | 200 (10–2 000) | yes | picture storage, trash included |
| `WORKSHOP_REFERENCE_UNATTACHED_HOURS` | 24 (1–720) | yes | an unused upload moves to the trash after this |
| `IMAGE_REFERENCE_RETENTION_DAYS` | 30 (1–365) | yes | media reference pictures no card or job needs move to the trash |
| `WORKSHOP_FINISH_NOTE_MAX_CHARS` | 300 (0–1 000) | yes | the studio finish's note |
| `AI_VISION_MAX_IMAGES` | 4 (1–8) | no | pictures per gateway call |
| `AI_VISION_TOKENS_PER_IMAGE` / `AI_VISION_TOKENS_PER_IMAGE_MAX` | 1 600 (256–10 000) / 8 000 (1 600–50 000; not below the floor) | no | the per-picture input-token estimate's floor and cap |
| `AI_VISION_MAX_BYTES` | 4 MiB (64 KiB–5 MiB) | no | one input picture |
| `AI_VISION_MIN_SIDE` / `AI_VISION_MAX_SIDE` / `AI_VISION_MAX_PIXELS` | 32 (16–1 024) / 8 000 (512–16 384) / 40 000 000 (1 M–100 M) | no | input picture dimensions |
| `IMAGE_EDIT_ENDPOINT_PATHS` | `{}` | no (a settings dict, not an env var) | per image row, the edit path under its own `base_url` |

"Forwarded by compose" means listed in `deploy/docker/compose.yml`'s
`&backend_env` (so `deploy/docker/.env` changes it after a restart); the
others keep their settings defaults in the stack. Every value is
boot-validated (`ImproperlyConfigured` outside its range).

### 12.6 Preflight rows (Phase 7b)

| Row | PASS | WARN / FAIL |
|---|---|---|
| `ai_image_inputs` (kernel) | the flagged rows listed (`vision: …; reference: …`), or none (flagging is an owner step) | WARN: a metered vision row without a price or ceiling, or a metered reference row without `ceiling_price_per_image` |
| `workshop_pack` (detail added) | `voice route: on` or `off`; `vision: local yes/no, any yes/no`; `finish: local yes/no, any yes/no` | FAIL: the build-from-image prompt is missing; WARN: its purpose is not in the `workshop` budget row, or pictures were uploaded but no row can see them; `voice route: NOT registered` / `registered while off` flags a mismatch |
| `workshop_sanitizer` | a built-in PNG with `tEXt` and a JPEG with `APP1` come out clean | FAIL: anything of either survived, or a fixture was refused |
| `workshop_vision_usage` | every picture went only to a row flagged for it | FAIL: a `ModelUsage` row with a `vision` block on a row without `supports_vision`, or an `image.generate` row with a `reference_image` block on a row without `supports_image_reference` |

### 12.7 Error codes (Phase 7b)

| Code | Meaning / fix |
|---|---|
| `workshop_reference_invalid` | the picture is not a PNG/JPEG the closed grammar keeps (the reason is shown); re-save it as PNG or JPEG |
| `workshop_reference_too_large` | over the upload cap |
| `workshop_reference_daily_cap` | `WORKSHOP_REFERENCES_PER_DAY` reached |
| `workshop_reference_storage_full` | `WORKSHOP_REFERENCE_STORAGE_MAX_MB` reached (empty the trash or raise it) |
| `workshop_vision_unavailable` | no chat row flagged `supports_vision` serves the build's class (§12.4 step 3) |
| `workshop_finish_pending` | a studio finish of this build is still waiting for its card or job |
| `workshop_finish_unavailable` | no image row that takes a reference picture serves the class (§12.4 step 5) |
| `reference_unavailable` / `reference_not_allowed` (media card) | the named reference picture is missing, trashed or another workspace's (no card is made) / a reference named from an unattended context such as a flow step (only the owner's web path may carry one) |

A draft that is missing, expired or foreign is a plain 404; `POST calls`
naming a non-live draft is `invalid`.

### 12.8 Go / no-go (Phase 7b, owner)

Over two weeks with the pack on: at least three voice drafts opened and
at least one sent; **zero** `WorkshopCall` rows created without an
owner-web `POST calls` (every call has a web `request_id`); at least three
picture builds, at least two valid on the first try; `workshop_vision_usage`
PASS throughout (zero vision rows on a row without `supports_vision`, zero
reference rows on a row without `supports_image_reference`); zero stored
pictures with metadata (`workshop_sanitizer` PASS and a sampled check); at
least one studio finish approved and kept; no `workshop` or `image` budget
overrun; the kernel-only CI job green throughout.

| Period | Drafts opened / sent | Calls without a web `request_id` | Picture builds / valid first try | `workshop_vision_usage` | Pictures with metadata | Finishes approved and kept | Overruns | Kernel-only CI | Result |
|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | |

**No-go** options: `WORKSHOP_VOICE_ROUTE=false`; turn the vision/reference
flags off on every row (`set_provider_image_inputs <row> --vision off` /
`--reference off`), which disables picture-in and the finish without a
deploy; or keep the pack off.

### 12.9 Test evidence (Phase 7b; no network, no real model or image call)

- `backend/apps/modules/workshop/tests/test_workshop_7b_e2e.py` (mocked
  gateway adapter and the fake image row; the `connect` guard on; on-commit
  dispatch executed, Celery eager): a node voice turn → one draft (zero
  `ModelUsage`, zero `WorkshopCall`) → opened (still zero) → sent (build
  v1, the draft used) → a PNG with `tEXt` and a JPEG with GPS EXIF stored
  and served without them → a build from the PNG (v1 of a second build,
  one `workshop.build_from_image` row with a `vision` block, the adapter
  got the sanitised bytes) → a studio finish (one pending human/web card,
  no usage, no job) → approved over the approvals API → one succeeded job
  with the snapshot's sha256, the image `done` in `finishes`, on the
  receipt and served by media. 1 passed.
- `frontend/e2e/workshop-7b.e2e.ts` (Playwright): a web voice turn (the
  chat endpoint with `input_mode: "voice"`) → the draft strip's "Aç"
  (prefill, zero `POST calls`) → "Gönder" (v1) → "Görsel ekle" with a PNG
  carrying a `tEXt` canary (the served picture has neither) → a picture
  build ("görselden" on the receipt) → "Stüdyo fotoğrafı iste" → "Onayla"
  on `/approvals` → "Hazır" and the photograph served; every request on
  the app's own origin. Chromium runs WebGL on SwiftShader
  (`--use-angle=swiftshader --enable-unsafe-swiftshader`, set in the
  spec). **Run at closeout** against an isolated backend — its own
  database on the compose Postgres, `seed_ai_defaults`, `bootstrap_owner`,
  `runserver` on 127.0.0.1:8011 with `AI_FAKE_PROVIDER=true`,
  `WORKSHOP_ENABLED=true`, `CELERY_TASK_ALWAYS_EAGER=true` — and `next dev`
  on :3001 (the shared stack untouched; the database dropped afterwards):
  1 passed three times in a row (15–21 s), and `e2e/workshop.e2e.ts`
  still passed in the same run. Owner command against a stack with the
  pack on and the fake provider:
  `cd frontend && E2E_MANAGE_CMD="docker compose -f ../deploy/docker/compose.yml exec -T web uv run python manage.py" npx playwright test e2e/workshop-7b.e2e.ts`.
- Per branch: `test_voice_route.py` (and the vectors file),
  `test_drafts.py`, `test_permissions_drafts.py`; `ai_core/tests/`
  `test_images_sanitize.py`, `test_image_inputs.py`,
  `test_image_reference.py`, `test_vision.py`;
  `media/tests/test_references.py`; `test_references.py`,
  `test_build_from_image.py`, `test_permissions_references.py`,
  `test_finish.py`, `test_permissions_finish.py`, `test_preflight.py`;
  frontend `WorkshopView.test.tsx`, `ReferencePicker.test.tsx`,
  `FinishPanel.test.tsx`, `stage/snapshot.test.ts`, `drill.test.tsx`.

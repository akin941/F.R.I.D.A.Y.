# Runbook — Workshop, the first module pack (Phase 7)

Status: written with `chore/p7-closeout` (2026-12-12), after the four
Phase 7 feature branches merged into `integ/phase-13` (ADR-026, Proposed;
becomes Accepted on the owner's review). It gathers every owner step and
limit of the phase in one place; the design stays where it was written.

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
their "As landed" notes, "Closeout").

Contents: 1 what changed · 2 owner steps · 3 settings and caps ·
4 reading the receipt · 5 exporting to a slicer · 6 limits ·
7 preflight rows · 8 error codes · 9 go/no-go · 10 residual risks ·
11 test evidence.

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
plus Phase 7b's voice-route settings: `WORKSHOP_VOICE_ROUTE` (default
`true`; `false` is ADR-027 decision 2's rollback), `WORKSHOP_DRAFT_TTL_HOURS`
(24), `WORKSHOP_MAX_LIVE_DRAFTS` (20) and `ASSISTANT_PACK_ROUTE_SLOW_MS`
(200). The
validator limits and the remaining settings keep their defaults there;
setting them in `deploy/docker/.env` has no effect unless they are added to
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

- Text in only: no picture or floor-plan in, no studio-photo finish, no
  voice route, no webcam hand tracking, no sends to print services, no
  spec import, no GLB export, no CSG booleans, no joints or physics, no
  sharing — all deferred (brief "Deferred", Phase 7b or later).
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

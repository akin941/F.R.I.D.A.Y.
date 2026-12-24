# ADR-026: Workshop, the First Module Pack (Declarative 3D Builds)

## Status
Proposed 2026-12-12 — written with the Phase 7 brief
(`docs/prompts/phase-7-workshop/brief.md`) and committed with it on
`docs/p7-brief`. Each implementing branch adds an "As landed" note to the
decision it implements. Revised the same day after the brief's
independent review (REVISE): decisions 1, 2, 4, 5 and 6 sharpened (no
`independence` contract until a second pack, the pack physically removed
in the kernel-only job, one owner of the triangle counts, explicit output
caps, worst-case cap checks); re-reviewed the same day: decision 6's
pack checks are spend-only and the per-call worst case is the gateway's
(new code `workshop_call_over_cap`). Becomes Accepted on the owner's review after the
Phase 7 closeout. **Supersedes** the Workshop design notes in MASTER_PLAN
"Roadmap update 2026-11-20" → "Backlog" where they differ (the
sandboxed-iframe law, decision 3 below). **Makes ADR-002's module-pack
rule concrete** (the first `apps.modules.*` package and its import
contracts). Builds on ADR-001, ADR-003 (with its 2026-11-20 amendment as
implemented by ADR-023), ADR-004, ADR-008 (write classes), ADR-009 and
ADR-016 (unattended deny). Decision 3's frontend drill is amended in one
place by ADR-027 decision 7 (Proposed 2026-12-12, Phase 7b: a single
exact-path exception for the image encoder helper).

## Context
Phase 7 "Workshop" — "Friday, bana bir saat mekanizması tasarla" → a live,
editable 3D model — was kept as number 7 and moved to the backlog on
2026-11-20 (owner decision d8). The owner scheduled it on 2026-12-12.

The two third-party prompt packs that inspired it ("Give Your Friday a
Workshop", "Friday 3D Builds: Draft to Showpiece") have the model **write
JavaScript** that draws the scene, and run it in the browser. The 2026-11-20
backlog note kept that idea but fenced it: model-written code would run
only in a sandboxed, separate-origin iframe (`sandbox="allow-scripts"`,
strict CSP, `connect-src 'none'`, postMessage only) with a drill test that
fails if `allow-same-origin` ever appears.

Three facts shape the decision:

1. A sandboxed iframe still **executes attacker-influenced code**. The
   model's output is steered by whatever reaches its prompt; the sandbox is
   then the only barrier, and its strength depends on browser behaviour,
   on a separate origin Friday does not have today (the stack serves one
   origin on 127.0.0.1), on a CSP Friday does not ship today (the current
   header is `frame-ancestors` only; `frontend/src/lib/security-headers.ts`),
   and on every future change to the frame keeping all of that intact.
   Resource abuse (an infinite loop, a GPU hang, a memory bomb) is not
   stopped by the sandbox at all.
2. What the owner actually wants from Workshop — mechanisms built from
   gears, shafts, plates, housings, with labels, simple motion, a teardown
   view and a printable file — is expressible as **data**: a list of parts
   from a closed set of primitives with parameters, transforms, a
   hierarchy, a material and optional labels and motion.
3. Data can be **validated before anything is drawn**, exported (STL/JSON)
   and replayed without a browser, versioned as immutable rows and patched
   part by part. Code can be none of those things cheaply.

There is no `apps/` package yet; `backend/pyproject.toml` notes that "the
module-pack contracts … land together with the first module pack".

## Decision

1. **Workshop is the first module pack.** It lives in
   `backend/apps/modules/workshop/` (Django app label `workshop`; new empty
   packages `backend/apps/__init__.py` and `backend/apps/modules/__init__.py`;
   `apps` joins import-linter's `root_packages`). Import contracts, added by
   the pack's first branch:
   - **every kernel app** (the full `root_packages` list except `config`,
     `mcp` — the MCP SDK, analysed only so a contract can name it — and
     `apps`: `core`, `accounts`, `workspaces`, `audit`, `ai_core`,
     `assistant`, `memory`, `knowledge`, `tasks`, `approvals`, `tools`,
     `agents`, `skills`, `integrations`, `harness`, `connectors`, `deploys`,
     `ops`, `voice`, `hud`, `nodes`, `proactive`, `flows`, `channels`,
     `sandbox`, `mcp_server`, `intents`, `media`, `journey`) **must not
     import `apps.modules`** (one contract, tests included — a kernel test
     that needs the pack belongs in the pack);
   - `ai_core` keeps its own contract and gains `apps` in its forbidden list;
   - a module pack may import kernel apps (no contract restricts that
     direction), but **must not import `config`** (the composition root
     wires the pack, never the reverse);
   - module packs must not import each other — written as an
     `independence` contract by the branch that adds the **second** pack
     (with one pack there is nothing for such a contract to check, so none
     is added now; the `pyproject.toml` comment records the rule).
   Only the composition root (`config/settings`, `config/urls.py`,
   `config/celery.py`) names the pack: the settings append it behind
   `WORKSHOP_ENABLED`, and the URL and beat wiring key on the app being in
   `INSTALLED_APPS`, with no top-level import of the pack.
   Where the kernel needs to show something about a pack (a preflight row),
   it exposes a **registration point** in the kernel (`ops.extensions`) that
   the pack calls from `AppConfig.ready()`; the kernel never looks the pack
   up.

2. **The pack is optional and off by default.** `WORKSHOP_ENABLED`
   (env, default `false`, therefore off in dev and prod) makes `base.py`
   append `apps.modules.workshop` to `INSTALLED_APPS` (where the list is
   built); the URLs under `/api/v1/workshop/` and the beat entries follow
   the app being installed. `config/settings/test.py` runs after `base.py`
   has built the list, so it appends the app itself (and sets the flag);
   `config/settings/test_kernel_only.py` starts from the test settings and
   filters `apps.modules.*` back out. With the pack off the app is not
   installed: no URLs, no tasks, no preflight row, the frontend hides the
   nav item (its status probe answers 404), and existing tables are left
   untouched (turning it back on restores the data). CI runs the full
   kernel suite a second time with the pack **physically removed**: the
   kernel-only job runs `rm -rf backend/apps` before `manage.py check`,
   `makemigrations --check` and `pytest` under
   `config.settings.test_kernel_only`; that job must stay green. The main
   job's `makemigrations --check` runs with `WORKSHOP_ENABLED=true`, so
   drift in the pack's own migrations is caught too. Rationale for default-off: Workshop spends money on every build
   and is a hobby surface; the owner opts in per installation.

3. **Declarative builds; model output is never executed.** The model's
   only output is JSON: a *part stream* (`friday.workshop/v1`) for a new
   build, or *patch ops* (`friday.workshop.patch/v1`) for a change. A part
   has a stable id, a kind from a closed set (`box`, `cylinder`, `sphere`,
   `cone`, `torus`, `gear`, `extrusion`), numeric parameters, a transform,
   an optional parent id, a material from a closed palette, an optional
   text label anchored to the part, and an optional animation from a closed
   set (`rotate`, `oscillate`). The server validates it against a strict
   schema with hard caps (part count, numeric ranges, finite numbers only —
   `NaN`/`Infinity` rejected at parse time — no booleans where numbers are
   expected, unique ids, parents that exist, no cycles, nesting depth,
   label length and characters, total JSON size, duplicate keys rejected,
   unknown keys rejected). Anything invalid is the typed failure
   `workshop_invalid_output`, and **nothing of it is stored as a version or
   rendered** — never a partial build.

   **This replaces the sandboxed-iframe law of the 2026-11-20 backlog
   note.** Nothing the model writes executes, so there is nothing to
   sandbox. The attack surface is strictly smaller: the worst a hostile or
   confused model output can do is be (a) refused by the validator, or (b)
   accepted as a bounded, inert scene — at most `WORKSHOP_MAX_PARTS` parts
   and `WORKSHOP_MAX_TRIANGLES` triangles of geometry that Friday's own
   code generates. It cannot run a loop, open a connection, read a cookie,
   post a message or reach the DOM. No separate origin, CSP or iframe is
   needed, and none is added. In code:
   - no `eval`, `new Function`, `Function(...)`, string `setTimeout`/
     `setInterval`, dynamic `import()` of a computed specifier, `Worker` or
     `Blob` URL, `<iframe>`/`srcdoc`, `innerHTML`/`outerHTML`/
     `insertAdjacentHTML`/`document.write` or `dangerouslySetInnerHTML`
     anywhere in the Workshop frontend; labels are rendered as React text
     children only;
   - no `eval`, `exec`, `compile`, `__import__`/`importlib`, `pickle`,
     `marshal`, `subprocess`, `os.system`, `yaml.load`, Django `Template`
     or `mark_safe` anywhere in the pack;
   - a **drill test** on both sides fails the build if any of these sinks
     appears in Workshop code (static scan) or if a hostile spec (labels
     such as `<img src=x onerror=alert(1)>`, `</script>`, `{{7*7}}`,
     `__import__('os')`) reaches the DOM as anything but literal text or
     makes the server do anything but store inert strings (runtime test).

4. **Geometry is generated by Friday, once, on the server.** A pure-Python
   tessellator in the pack (standard library only: `math`, `struct`; no
   new dependency) turns a validated spec into per-part triangle meshes.
   The stage renders exactly those meshes (fetched as base64 little-endian
   `Float32`/`Uint32` arrays and decoded into typed arrays — numbers only),
   and the STL export is written from the same meshes. So the picture and
   the printable file cannot disagree, the export works without a browser
   (the shelf can export any saved version), and the geometry is unit
   tested. The per-kind triangle counts have a single owner, the validator
   module (`spec.triangle_count`), which the tessellator follows and its
   tests assert, so the triangle cap is checked before any geometry is
   built. Client-side `STLExporter` was rejected: it would make the export
   depend on a live WebGL scene, put the only geometry code where Python
   tests cannot reach it, and let three's primitive tessellation drift from
   what the file contains. Units are millimetres. The STL is binary with a
   fixed 80-byte header (never the build title) and parts are unioned by
   concatenation (no boolean CSG in this phase).

5. **Every model call goes through the InferenceGateway** (ADR-003) with
   one of three purposes — `workshop.classify` (cheap tier: "is this a new
   build or a change to the open one?"), `workshop.build` (strong tier) and
   `workshop.change` (mid tier) — each tier-mapped in `AI_PURPOSE_TIERS`.
   Each call uses a registered `PromptVersion` (`friday_workshop_classify`,
   `friday_workshop_build`, `friday_workshop_change`, seeded by the pack's
   own data migration), passes `workspace=`, `actor=` and `prompt_version=`,
   and is therefore recorded as `ModelUsage` (one row per attempt, one
   final row, shared `call_id`). The pack stores the final row's `call_id`
   on its own `WorkshopCall` row; a build's **cost receipt** is the sum of
   every `ModelUsage` row (attempts included) whose `call_id` belongs to
   that build's calls — never a number the pack computes itself. The
   originating web request id is restored in the worker so
   `ModelUsage.request_id` correlates with the owner's click. Nothing else
   enters the prompt: no memory, no core blocks, no retrieval, no tools —
   only the owner's instruction and, for a change, the current spec
   (fenced as data, with the pack's own fence that neutralises both block
   tags). Each prompt version sets an explicit `max_tokens` (classify 64,
   change 8 000, build 24 000) and a temperature — the only two parameters
   the adapters forward (there is no JSON mode; "JSON only" is enforced by
   the prompt and the validator). Without it the call would fall back to a
   row's 4 096-token cap and truncate builds, or have an unknown worst case
   that a budgeted purpose refuses. Tests mock the gateway
   (`ai_core.gateway.get_adapter`); a real-LLM test is nightly-only.

6. **Only an explicit owner action starts a model call.** The single entry
   point is the Workshop web API, gated by `core.owner_web.require_owner_web`
   (owner, a person, the web channel, a workspace they own) and refusing
   inside any unattended context. No tool is registered in `tools` for it,
   the chat router, the agent planner, flows (`flows.llm` remains the only
   flow purpose), proactive jobs, channels, the MCP server and voice never
   reach it, and the gateway's own `deny_purpose_if_unattended` denies the
   three purposes in every unattended context because no allowlist names
   them. Spending is capped three ways, each refusal a typed code before
   any provider request:
   - **per build:** the pack refuses a call when the build's receipt has
     reached `WORKSHOP_BUILD_CAP_USD` (default 1.50 USD;
     `workshop_build_cap`), over the build's whole life. The per-call part
     is the gateway's alone: the `workshop` budget's session window
     (`budget_session=workshop:<build id>`, limit = the build cap)
     reserves every attempt at its worst case, skips a candidate that does
     not fit and tries the next, and refuses only when no candidate the
     call's selection would try fits — `workshop_call_over_cap`, a
     distinct code. The pack does not compute a worst case itself: a
     maximum over all eligible rows would refuse builds the gateway serves
     (a 15 / 75 USD placeholder row would make every build "cost"
     ≈ 1.88 USD although the gateway routes to a 3 / 15 USD row at
     ≈ 0.38). Because the session window looks one day back, a build can
     end above its cap by at most one call, whose own reservation is ≤ the
     cap. The default is sized so a first build (≈ 0.38 USD reserved at
     3 / 15 USD per million tokens and 24 000 output tokens) and several
     worst-case changes (≈ 0.20 USD each) fit; preflight warns when none
     of the candidates the gateway would try fits;
   - **per workspace per day:** the pack refuses once today's spend has
     reached `WORKSHOP_DAILY_CAP_USD` (3.00) or `WORKSHOP_CALLS_PER_DAY`
     calls were made (`workshop_daily_cap`); the per-call part is the
     `workshop` budget's daily window in the gateway;
   - **globally:** the `workshop` `AIBudget` row (monthly/daily/session,
     created once by the pack's own data migration from settings — the
     ai_core `0023` precedent; not by the kernel's `seed_ai_defaults`, which
     must carry no pack rows — owner-editable afterwards) and every other
     active budget that lists these purposes, enforced by the gateway with
     worst-case reservations (ADR-023); a refusal is
     `workshop_budget_exceeded`.
   One call is in flight per workspace (a partial unique constraint). A
   paid call is never retried by Workshop beyond the gateway's own
   retry/fallback: the task does not ack late, its soft time limit is below
   the lost-call timeout, a lost call is marked failed and never re-run, and
   a result arriving after that is discarded (compare-and-set from
   `running`; its cost stays on the receipt).

7. **Change, never restart; versions are immutable.** A change sends the
   current spec plus the owner's instruction and gets back patch ops
   (`add` a part, `update` named fields of a part, `remove` a part with an
   explicit `cascade`). The server applies them to a copy, validates the
   whole result, and stores it as a **new immutable version** of the build
   (`WorkshopVersion` rows refuse updates; `(build, number)` unique). An
   invalid patch adds no version. Reverting to any earlier version copies
   that spec into a new version (origin `revert`) with **zero model
   calls**; history is never rewritten. Opening a saved build from the
   shelf replays its stored spec and mesh with zero model calls.

8. **Workspace scoping and personal scope.** Every Workshop table carries
   `workspace_id` and every queryset reaching a view goes through
   `for_actor()` (ADR-001). In this phase builds live in the owner's
   **personal** workspace only: a company workspace is refused
   `personal_only` (the ADR-023 `media` precedent), because a company
   workspace's data rules (provider locality, members) are not designed
   for Workshop yet. Objects of another workspace answer 404.

9. **Deletes and retention (ADR-009).** Trashing a build is a reversible
   move (`deleted_at`; the default manager hides it; restore within
   `TRASH_RETENTION_DAYS`). Builds the owner never saved to the shelf move
   to the trash after `WORKSHOP_UNSAVED_RETENTION_DAYS`; trashed builds are
   purged after `TRASH_RETENTION_DAYS` by the pack's daily retention task —
   the same retention rule every trash-able kernel row follows. There is
   **no early purge** in this phase: the gate-class `purge_trash` tool lives
   in `tools` (kernel), which may not import the pack; a pack hook for it is
   deferred (Phase 7b). Exports (STL, JSON) are downloads to the owner's
   own browser, not external sends, so they need no approval card; each is
   audited (`workshop.exported`).

10. **Local only.** No new host, published port, sidecar, secret, Python
    or npm dependency, and no model or binary download. The frontend uses
    the `three` and `@react-three/fiber` versions it already pins (orbit
    controls from `three/examples/jsm`).

## Consequences
- New: the `apps` package, the `workshop` app (models `WorkshopBuild`,
  `WorkshopVersion`, `WorkshopCall`), three purposes and prompt templates,
  the `workshop` `AIBudget` row, settings `WORKSHOP_*` (documented in
  `.env.example`), the kernel registration point `ops.extensions` and the
  `workshop_pack` preflight row, module-pack error codes in
  `core/error_codes.py` (strings only), a second CI job (kernel only), the
  `/workshop` page and its BFF routes.
- The kernel gains no import edge to the pack; the pack's edges into the
  kernel are `core`, `workspaces`, `accounts`, `audit`, `ai_core` and `ops`
  (`ops.extensions` only).
- Threat model (summary). Attacker-influenced input is limited to the text
  the owner pastes into the prompt box and, on a change, the earlier model
  output re-sent as the current spec. Such input can make the model produce
  an invalid spec (refused, the call still costs money and is on the
  receipt), a valid but unwanted scene (bounded, inert, revertable), or
  labels with hostile text (rendered as text). It cannot execute anything,
  start a call without the owner's click, exceed the caps, reach another
  workspace, or make Friday contact any host other than the configured
  model provider.
- Residual risks: (1) money — a determined owner can still spend up to the
  caps on invalid outputs; the receipt makes it visible. (2) A valid spec
  can still be heavy (up to the triangle cap); the stage caps pixel ratio
  and renders on demand. (3) Unioned, overlapping solids in the STL are
  not a manifold boolean union; most slicers accept them, some warn.
  (4) The owner's prompt goes to the configured provider (cloud unless the
  owner picks "local only" for the build); no other personal data is sent.
- Deferred (Phase 7b or later): picture/floor-plan in (vision), the
  studio-photo finish through ADR-023's `image.generate`, the voice route,
  webcam hand tracking, sends to 3D-printing services (an external send,
  gate-class), spec import, a pack hook for `purge_trash`, company
  workspaces, CSG booleans, joints/physics, GLB export.

## As landed

### Branch 1 `feat/p7-workshop-pack` (decisions 1, 2, 3 static drill, 7, 8, 9)
- **Decision 1.** `backend/apps/` + `apps/modules/` (empty packages) and
  `apps.modules.workshop` (label `workshop`). `pyproject.toml`: `apps` in
  `root_packages` and `testpaths`; contracts "kernel apps must not import
  module packs" (all 29 kernel root packages, no `ignore_imports`) and
  "module packs must not import the composition root"; `ai_core`'s
  contract forbids `apps`. No `independence` contract (one pack). A probe
  `from apps.modules.workshop import models` in `ops/extensions.py` breaks
  `lint-imports` (tried locally, reverted). The kernel registration point
  is `ops/extensions.py` (`register_preflight`, `registered_preflight`);
  `manage.py preflight` runs `ops.preflight.run_registered_checks()` after
  the kernel checks. The root `conftest.py` empties that registry for tests
  outside `apps/`, so a kernel test sees the same preflight output with or
  without the pack (the kernel-only job's condition).
- **Decision 2.** `WORKSHOP_ENABLED` (default false) appends the app in
  `base.py`; `config/urls.py` and `config/celery.py` key on
  `INSTALLED_APPS` with string references only (the beat entries are read
  when a schedule is built). `config/settings/test.py` installs the pack
  only when `apps` exists in the checkout (`importlib.util.find_spec`, no
  import), so a subprocess loading the test settings still boots in the
  kernel-only job; `test_kernel_only.py` filters `apps.modules.*` out. CI:
  the main job's `makemigrations --check` runs with `WORKSHOP_ENABLED=true`;
  the new `backend-kernel-only` job greps for `apps.modules` outside
  `config/` and `apps/`, runs `rm -rf apps`, then `check`, `makemigrations
  --check` and `pytest`. `make test-kernel-only` runs the same on a
  scratch copy of the repository without `backend/apps`.
- **Decision 3 (static half).** `tests/test_drill.py` scans every non-test
  module of the pack; the runtime drills are branches 2a/2b/3.
- **Decisions 7-9.** Models and `0001_initial` as the brief's D2 (plus
  `WorkshopCall.error_reason`/`error_path` for the D3 reason and path);
  the partial unique constraint `workshop_one_call_in_flight`;
  `WorkshopVersion.save()` refuses updates and its queryset refuses
  `update()`/`bulk_update()`. `spec.py` is the validator, the triangle
  budget's single owner and the patch applier. Revert is zero model calls;
  trash/restore/retention as decision 9 (the purge unhooks the PROTECT
  `current_version` first; `ModelUsage` rows stay).

### Branch 2b `feat/p7-workshop-geometry` (decision 4, decision 3 runtime drill for exports)
- **Decision 4.** `apps/modules/workshop/geometry/` (standard library
  `math` + `struct` only, no Django import): `meshes.py` (one function per
  kind; box/sphere/torus centred, cylinder/cone/gear/extrusion along +Z
  from z=0; vertices shared only within a smooth surface, own copies on
  every flat face and hard edge), `gear.py` (the involute outline, 16
  points per tooth in strictly increasing angle within `(0, 2π]`, chord
  below the base circle; the bored gear's annulus strip), `transforms.py`
  (`T·Rx·Ry·Rz·S` down the parent chain, three's Euler `XYZ`), `stl.py`
  (fixed 80-byte header `Friday Workshop STL v1`, world transforms baked,
  `84 + 50 × triangles` bytes), `GEOMETRY_VERSION = 1`. The tessellator
  imports the `GEAR_*`/`SPHERE_RINGS` constants and `triangle_count` from
  `spec.py` and raises if a mesh ever differs from it; the tests assert the
  equality, closed welded meshes (1e-6 mm), outward winding and no
  degenerate triangle for every kind and parameter edge. Golden fixtures
  `tests/fixtures/golden_clock.json` and `golden_chain.json` hold the
  spec, triangle count, STL size and world-space vertex samples (expected
  values from an independent step-by-step rotation; branch 3's vitest
  checks three's `matrixWorld` against the same samples within 1e-4 mm).
  `views_export.py`: `GET …/versions/<n>/mesh` (base64 LE
  `Float32`/`Uint32`, `label_anchor` as a local `[x, y, z]` vertex — the
  bounding-box anchor point: Z up, `front` −Y, `back` +Y — `bbox`, totals;
  `private, max-age=31536000, immutable`; cached in the default cache —
  Redis in the stack — under `workshop:mesh:g<GEOMETRY_VERSION>:<spec_sha256>`
  for 7 days; a cache outage only costs a rebuild), `export.stl`
  (`model/stl`) and `export.json` (the canonical stored spec), both
  `attachment; filename="workshop-<first 8 hex of the build id>-v<n>.<ext>"`
  and a `workshop.exported` audit row (`format`, `number`). Preflight row
  `workshop_geometry` (golden triangle count, STL byte length, header).
  **Measured** (a spec of exactly 150 000 triangles: five bored 200-tooth
  gears and three tori; owner's machine, Apple M3, Python 3.12): tessellate
  0.04 s, STL 0.10 s, total 0.14 s; the uncached mesh request 0.20 s for a
  5.1 MB body. The test bound is a loose 20 s; the CI timing is printed by
  the same test (`pytest -s`) and is recorded at closeout.
- **Branch 1 review follow-up.** `spec.validate_spec` turns every float
  equal to zero into `0.0` before hashing and storing: Postgres `jsonb` has
  no negative zero, so a stored `-0.0` would make `spec_sha256` differ from
  the re-read row (a test stores a `-0.0` spec, re-reads it and compares
  the hash and the JSON export).

### Branch 2a `feat/p7-workshop-builder` (decisions 3 runtime drill, 5, 6)
- **Decision 5.** `builder.py` makes every call through
  `InferenceGateway.complete` with `workshop.classify|build|change`, the
  active `PromptVersion`, the build's workspace, the owner as actor,
  `context_report["workshop"]` (`build`, `call`, `op`; `build` is null for
  a classify call, which may lead to a new build) and
  `budget_session="workshop:<build id>"`; `provider_class=local` sets
  `personal_data` and `local_only`. The worker restores the originating web
  request id (`core.context.request_id_var`). The pack's own fence
  neutralises both block tags in both blocks and the prompt copy of the
  spec escapes `<`, `>`, `&`. Prompts are `prompts/<name>.md`, seeded with
  `max_tokens` 64 / 8000 / 24000 by `0002_prompts_and_budget`, which also
  creates the `workshop` budget (`get_or_create` from settings) and adds
  `WorkshopCall.routed_by` (the classify call a follow-up build/change call
  came from, so the client can follow an `auto` request).
  `manage.py workshop_seed` re-creates deleted rows and never edits one.
  The receipt (`GET builds/<id>/receipt`) is every `ModelUsage` row of the
  build's workspace whose `call_id` is one of the build's calls or whose
  `context_report["workshop"]` names the build or one of its calls (lost
  calls included), grouped per call and per provider; it also reports the
  effective daily cap (the lower of `WORKSHOP_DAILY_CAP_USD` and the budget's
  daily window).
- **Decision 6.** `POST calls` checks, before any model call: no
  unattended context (`workshop_unattended_denied`, the denial recorded
  through the run's recorder), the owner over the web in the personal
  workspace, the instruction, one call in flight (pre-check plus the
  partial unique constraint's `IntegrityError`, both `workshop_busy`), the
  build's receipt and version count, the day's spend, call count and the
  `workshop` budget's daily window. The task repeats them after its
  `pending -> running` compare-and-set; `BudgetExceeded` maps session ->
  `workshop_call_over_cap`, daily -> `workshop_daily_cap`, anything else ->
  `workshop_budget_exceeded`. `run_call` is `acks_late=False`,
  `soft_time_limit` = timeout - 60 s, `time_limit` = timeout - 30 s; the
  outcome lands only through a compare-and-set from `running`. The minute
  sweep (`workshop.tasks.sweep_calls`) fails a lost running call, and a
  pending call older than the timeout (its re-publish lost as well),
  `workshop_call_lost`; a pending call older than 60 s is re-published once
  (a re-publish moves the row's `updated_at` off its `created_at`). A
  no-op patch and the version cap end the call `refused`, a moved base
  `failed`. Preflight folds the prompt (FAIL), budget (WARN) and gateway
  candidate (WARN when none fits the build cap) items into the
  `workshop_pack` row and adds the sweep to `workshop_beat`.
- **Decision 3 (runtime half, builder).** `tests/test_drill_builder.py`.

### Branch 3 `feat/p7-workshop-ui` (decisions 2 nav, 3 frontend drill, 4 stage)
- **Page and BFF.** `/workshop` (`src/app/(shell)/workshop/`, listed in
  `src/proxy.ts`) renders `components/workshop/WorkshopView.tsx`: prompt
  box (Otomatik / Yeni yapı / Bu yapıyı değiştir, "Yalnızca yerel model"
  -- the open build's `provider_class` via `PATCH`, or the next new
  build's), stage, part list, version timeline (view / "Bu sürüme dön"),
  shelf (raf / son yapılar / çöp kutusu; open, rename, unshelve, trash,
  restore), cost receipt and the STL/JSON downloads as plain
  `<a href="/api/workshop/…/export.(stl|json)" download>` links. One BFF
  route per D7 endpoint under `src/app/api/workshop/`; segments validated
  before interpolation (UUIDs, version numbers `^[1-9][0-9]{0,5}$`);
  `POST calls` forwards its 202 `{call}` body (`proxyMutation` gained
  `acceptedBody` and a validated `query`); the mesh passes through as text
  with the backend's immutable `Cache-Control`; the downloads stream the
  backend's bytes only when the type and the fixed
  `workshop-<8 hex>-v<n>.<ext>` attachment filename are the expected ones
  (else 502). The page follows a call by polling `GET calls/<id>` (1.5 s,
  ×1.5, at most 5 s), follows a classify call's `follow_up`, resumes the
  status probe's `in_flight_call`, and announces outcomes, D8 codes and D3
  reasons (Turkish, `tr.workshop`) in live regions.
- **Decision 2 (frontend).** The nav item "Atölye" carries
  `requires: "workshop"` (`nav.ts` `visibleNavGroups`); the sidebar asks
  `GET /api/workshop/status` once per session (`queryKeys.workshopProbe`,
  no retry, no refetch) and shows the item only on a 200. With the pack off
  the page says so (the probe's 404).
- **Decision 4 (stage).** `components/workshop/stage/StageGL.tsx` +
  `scene.ts` are the Workshop's only three.js modules, reached only through
  `WorkshopStage.tsx`'s dynamic `import()`; `hud-scan.test.ts` and
  `scripts/check-hud-bundle.mjs` now allow exactly `/hud` and `/workshop`
  to reach the three.js chunk, lazily. R3F `Canvas` with `dpr={[1, 2]}`,
  `frameloop="demand"` unless an animation plays (paused by default under
  `prefers-reduced-motion`), three's `OrbitControls` wired by hand (no
  drei), ACES filmic with a fixed exposure, constant lights, palette
  materials only (`lib/workshop/palette.ts`, every component clamped to
  [0, 1], no emissive), Z-up camera fitted to the bounds, WebGL context loss
  -> retry button, a focusable stage (arrow keys pan). Guard pass
  (`lib/workshop/mesh.ts`): base64 -> LE `Float32`/`Uint32` via `DataView`;
  a part with a non-finite number, an out-of-range index, malformed buffers
  or disagreeing counts is skipped ("Parça gösterilemedi"); the declared and
  the decoded triangle totals are checked against `caps.max_triangles`
  (never above 500 000). Per part the scene graph is `explode · node(T·R) ·
  anim · scaled(S) · mesh`, so at rest it is the backend's `T·Rx·Ry·Rz·S`
  (Euler XYZ) down the parent chain; `scene.test.ts` checks three's
  `matrixWorld` against both golden fixtures' samples within 1e-4 mm.
  Labels are an HTML overlay of React text children positioned per frame
  from the projected anchor vertex, hidden behind the camera.
  **Teardown, as landed:** top-level parts move away from the assembly
  centre as D12 says; in addition each nested part separates from its
  parent by half that amount (along the offset between their centres, or
  +Z when concentric), because most builds hang every part under one base
  part and a top-level-only teardown would not move anything.
- **Decision 3 (frontend drill).** `components/workshop/drill.test.tsx`:
  the static scan of the four Workshop trees (no allowlist; the drill file
  excluded by exact path), a scanner self-test per rule, and the runtime
  case (hostile labels are literal `textContent` in the part list and the
  label overlay, no `img`/`script`/`iframe`, `eval`/`Function` spies never
  called during the render).

## Closeout (`chore/p7-closeout`)
Status stays **Proposed** until the owner's review (runbook §2.1).
- **E2e.** `backend/apps/modules/workshop/tests/test_workshop_e2e.py`
  (mocked gateway adapter only; the `connect` guard on; the after-commit
  dispatch executed with eager Celery): owner types → `auto` with no open
  build skips classify → build v1 → change v2 → an invalid change (no v3;
  the call `invalid_output` on the receipt) → revert to v1 (v3, zero
  `ModelUsage` rows) → shelf → reopen (zero rows) → STL and JSON export →
  trash → restore; a second build spending its cap, then `429
  workshop_build_cap` with no adapter call. `frontend/e2e/workshop.e2e.ts`
  (Playwright) drives the same story in the browser against the dev stack
  with the fake provider; the FakeAdapter gained hand-written answers for
  the three `workshop.*` purposes (a spec, a patch, a `change` intent;
  `ai_core` still imports no pack) and `test_fake_fixtures.py` validates
  them with the pack's own validator. CI's `e2e` job sets
  `WORKSHOP_ENABLED=true`.
- **Counting notes (decision 6).** An `auto` request on an open build
  creates **two** `WorkshopCall` rows — the classify call and its
  follow-up build/change — and so counts twice toward
  `WORKSHOP_CALLS_PER_DAY`. The receipt's lookup ORs the build's `call_id`
  set with JSON-key matches on `context_report["workshop"]` (`build`,
  `call`); the JSON-key half cannot use the `call_id` index, so the scan
  is bounded by the indexed `workspace` + `purpose__in` filter (the
  workspace's `workshop.*` rows only).
- **Review follow-ups (branches 2a, 2b, 3).** Backend: the receipt joins
  `provider` and `prompt_version__template` (one query regardless of the
  number of calls; a query-count test); a call's and a provider line's
  `latency_ms` is now the **sum** of their attempts' latencies (was the
  maximum; the page's label reads "toplam … ms"); `_deny_unattended`
  documents why turning the `BaseException` `UnattendedDenied` into a
  `WorkshopError` is safe only on that refuse-before-any-call path;
  `clean_instruction` also strips invisible format characters (Unicode
  `Cf`: zero-width spaces/joiners, bidi overrides and isolates, the soft
  hyphen, the BOM) and the whole U+E0000–E007F tag block; `GET calls/<id>`
  scopes through a plain `for_actor()` builds queryset (no
  `Count`/`Exists` annotations in the `build__in` subquery); the ear
  clipper treats a vertex as convex only above a relative epsilon
  (`1e-12 × span²`), keeps the most-convex-vertex fallback and a test now
  drives it (a degenerate profile still yields `n − 2` triangles).
  Frontend: the call poll stops on a permanent 4xx (`isPermanentApiError`:
  a 4xx other than 408/429), forgets the call and shows an alert; the
  finished-call state updates moved out of the query function into an
  effect keyed on the call and its status (idempotent per call); the nav
  probe retries a transient failure once, then every minute and on
  reconnect (a definite 4xx answer is kept for the session), so one blip
  no longer hides "Atölye" for the session; the mesh guard checks each
  part's buffer lengths against `vertex_count × 12` and
  `triangle_count × 12` before decoding or allocating.
- **Timing (decision 4).** The 150 000-triangle test at closeout: tessellate
  0.04 s, STL 0.10 s, total 0.13 s on the owner's machine; a CI figure was
  not measurable from the implementing session, so the owner's-machine
  figure above stands.
- **Build, bundle, accessibility.** `npm run build` green;
  `check:hud-bundle` ok (three.js reachable from `/hud` and `/workshop`
  only, lazily); an axe-core pass on `/workshop` (WCAG 2.0–2.2 A/AA tags,
  light and dark, a build open) found 0 violations, and a keyboard pass
  reached every control with a visible focus ring. The label overlay
  stays `aria-hidden`: the part list carries the same labels as text.
- **Runbook** `docs/runbooks/workshop.md`: enable/disable, settings and
  caps, the first real build (an owner step: it costs money), reading the
  receipt, exporting to a slicer, limits, preflight rows, error codes,
  go/no-go, residual risks, test evidence.

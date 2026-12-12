# Phase 7 — Workshop (brief)

Status: written 2026-12-12 after Phase 21 closed on `integ/phase-13` (tip
`c85f715c`, "Merge chore/p21-closeout"; `docs/research/2026-12-friday-v2-plan.md`
§G). Phase 7 kept its number when it moved to the backlog on 2026-11-20
(owner decision d8, MASTER_PLAN §AA "Stable-numbering rule"); **the owner
scheduled it on 2026-12-12**. Integration branch: `integ/phase-13`. Not
started; every branch below is reviewed by an independent Claude Code
subagent on Sonnet 5 (APPROVE) before it merges. Everything stays on this
machine (127.0.0.1): no new host, published port, sidecar, secret, Python
or npm dependency, and no model or binary download. **ADR-026** (Proposed)
is written with this brief and lands with this docs change
(`docs/p7-brief`); each implementing branch adds an "As landed" note to the
decision it implements.

## Goal
"Friday, bana bir saat mekanizması tasarla" → a live, editable 3D model,
inside Friday's rules:

1. **Build.** The owner types a request on `/workshop`; one gateway call
   (`workshop.build`) returns a JSON *part stream*; the server validates
   it, tessellates it and stores it as version 1 of a new build; the stage
   shows it with orbit controls, labels, simple motion and a teardown
   (exploded) view.
2. **Change, never restart.** "Dişliyi büyüt, akrep milini uzat" sends the
   current spec plus the instruction (`workshop.change`) and gets back
   patch ops by part id; each accepted change is a new immutable version.
   Any version can be reverted to without a model call.
3. **Keep and export.** Builds saved to the **shelf** reopen with zero
   model calls; any version downloads as binary **STL** (for a slicer) or
   **JSON** (the spec).
4. **Know the cost.** A per-build **cost receipt** summed from `ModelUsage`
   (every attempt included), and hard caps per build, per day and
   globally.
5. **First module pack.** All of it lives in `backend/apps/modules/workshop/`
   (ADR-002's first `apps.modules.*` pack), optional and off by default; the
   kernel never imports it and keeps working with it removed.

**Nothing widens a rule:** the model writes data, never code (nothing it
returns is executed anywhere — ADR-026 decision 3); every call goes through
the InferenceGateway with its own purpose and a `ModelUsage` row; only the
owner's click on the web starts a call; every table is workspace-scoped
behind `for_actor()`; deletes are trash moves.

## Non-goals
- **No model-written code, no sandboxed iframe.** The 2026-11-20 backlog
  note's "model-written code runs only in a sandboxed, separate-origin
  iframe" is **replaced** by declarative builds (ADR-026 decision 3: nothing
  executes, so there is nothing to sandbox; strictly smaller attack
  surface). No iframe, no `srcdoc`, no Worker, no CSP change.
- No picture or floor-plan input (vision), no studio-photo finish
  (ADR-023's `image.generate`), no voice route, no webcam hand tracking, no
  sends to 3D-printing services — all Phase 7b or later ("Deferred").
- No CSG booleans (holes are profile/bore parameters, not subtractions), no
  joints, constraints, collision or physics; motion is a closed set of
  per-part animations, not a simulation.
- No company workspaces (`personal_only`, the `media` precedent), no
  sharing or publishing, no spec import, no GLB/OBJ export.
- No early purge (the gate-class `purge_trash` lives in `tools`, which may
  not import the pack; retention purges after `TRASH_RETENTION_DAYS`).
- No change to any kernel app's behaviour. Kernel edits are limited to: the
  `ops.extensions` registration point, the `workshop.*` purposes in
  `AI_PURPOSE_TIERS`, module-pack error codes in `core/error_codes.py`
  (strings), and the composition root (`config/`).

## Baseline (verified against the code, 2026-12-12)

### Module packs and import contracts
- `backend/apps/` does not exist. `backend/pyproject.toml` lists 29 kernel
  root packages plus `config` and `mcp`, and says (comment above the first
  contract) that "the module-pack contracts (kernel apps never import
  apps.modules.*; apps.modules.* may import kernel apps, one-way) land
  together with the first module pack". `ai_core` already has its own
  "must not import business apps" contract.
- ADR-002 names the rule; no pack has existed to enforce it.
- `INSTALLED_APPS` is a literal list in `config/settings/base.py`; URLs are
  included literally in `config/urls.py`; beat entries are a literal dict in
  `config/celery.py` (e.g. `media-retention-daily`).

### Gateway, purposes, prompts, budgets
- `ai_core.gateway.InferenceGateway.complete(purpose, messages, *, actor,
  workspace, prompt_version, params, context_report, on_usage,
  personal_data, budget_session, local_only, ...)`. One `ModelUsage` row per
  provider attempt, one final row per call, all sharing `call_id`;
  `on_usage(final_row)` is called once. `ModelUsage` carries `workspace`,
  `user`, `provider`, `prompt_version`, `purpose`, `request_id` (from
  `core.context.request_id_var`), tokens, `latency_ms`, `success`,
  `error_type`, `estimated_cost`, `context_report`, `call_id`, `attempt`,
  `is_final`.
- `deny_purpose_if_unattended(purpose)` runs first in `complete()`: inside
  any unattended context a purpose not in the context's
  `allowed_purposes` is denied (`core.unattended`).
- Every production `purpose=` literal must be in `AI_PURPOSE_TIERS` or
  `AI_UNTIERED_PURPOSES` (`ai_core/tests/test_purpose_coverage.py`, an AST
  scan of all backend `*.py` outside tests/migrations — it will scan
  `apps/` too).
- Prompts are `PromptTemplate` (unique `name`, `purpose`,
  `active_version`) + `PromptVersion` (`content`, `model_params`); kernel
  features seed theirs in `ai_core` data migrations (e.g.
  `0015_flows_draft_prompt.py`) and look them up by name
  (`flows/drafting.py::_prompt`).
- Budgets are `AIBudget` rows (`purposes`, `daily_limit_usd`,
  `monthly_limit_usd`, `session_limit_usd`). The session window counts rows
  tagged `context_report["budget_session"]` **at most one day back**.
  Metered attempts are reserved at worst-case estimate (ADR-023); a refusal
  raises `BudgetExceeded(budget, window)` with one `budget_exceeded` row.
  There is no single "global" budget row; each feature has its own.

### Scoping, owner checks, trash
- `core.db.WorkspaceScopedModel`, `WorkspaceScopedQuerySet.for_actor()`,
  `LiveWorkspaceScopedManager` (hides `deleted_at` rows; `all_objects` for
  trash/restore/purge).
- `core.owner_web.require_owner_web(actor, workspace, channel)` — owner,
  person, web channel, owns the workspace; closed codes `channel_forbidden`,
  `owner_required`.
- `media` (Phase 19, ADR-023) is the nearest precedent: owner-web only,
  company workspace refused `personal_only`, `kept` flag + retention to the
  trash, `TRASH_RETENTION_DAYS` (30) purge sweep, `media.tasks.retention`.
- `tools/purge.py` (`purge_trash`) imports each trash-able app's services;
  a pack cannot be added there without a kernel → pack edge.
- `core/error_codes.py` is the closed, flat set of API error codes; the
  frontend catalog test requires a Turkish entry for each in
  `frontend/src/lib/i18n/tr.ts`.

### Preflight
- `ops/preflight.py` imports each kernel app's checks directly; there is no
  extension point. `ops` may not be imported by several leaf apps, but no
  contract forbids a module pack from importing it.

### Frontend
- Next.js 16.4.6 (read `node_modules/next/dist/docs/` before writing
  routes — `frontend/AGENTS.md`), `three` 0.186.1, `@react-three/fiber`
  9.8.2, `@types/three` 0.186.0; no `drei`. The only R3F user today is
  `src/components/hud/orb/HudOrbGL.tsx`.
- Shell routes live under `src/app/(shell)/`; protected paths are listed in
  `src/proxy.ts`; nav items in `src/components/shell/nav.ts`; BFF routes
  under `src/app/api/<area>/` (e.g. `src/app/api/media/`) through
  `src/lib/bff-proxy.ts`.
- `src/lib/security-headers.ts`: the CSP is `frame-ancestors` only (no
  `script-src`), so the Workshop's no-execution guarantee cannot lean on a
  CSP; it rests on the code rules and the drill (D9).

## Decisions

### D1 — The pack, its contracts and the off switch (ADR-026 decisions 1–2)
- Layout: `backend/apps/__init__.py`, `backend/apps/modules/__init__.py`
  (both empty), `backend/apps/modules/workshop/` with `apps.py`
  (`name = "apps.modules.workshop"`, `label = "workshop"`), `models.py`,
  `spec.py` (schema + validator + patch applier: pure Python, no Django
  import), `geometry/` (tessellator + STL writer: pure Python), `builder.py`
  (gateway calls), `services.py`, `views.py`, `urls.py`, `tasks.py`,
  `prompts/` (the three prompt texts as `.md`, read by the data migration),
  `preflight.py`, `migrations/`, `tests/`.
- `pyproject.toml`: `apps` joins `root_packages`; new contracts:
  1. "kernel apps must not import module packs" — `forbidden`,
     `source_modules` = every kernel root package (the 29 in
     `root_packages` except `config`, `mcp`, `apps`), `forbidden_modules =
     ["apps.modules"]`, **no `ignore_imports`** (kernel tests that need the
     pack live in the pack);
  2. `ai_core`'s contract gains `apps`;
  3. "module packs must not import the composition root" —
     `apps.modules` → `config` forbidden;
  4. "module packs are independent" — `independence` over
     `apps.modules.workshop` (one member today; the second pack is added to
     the list).
  The comment above the first contract is updated (the contracts now
  exist).
- `WORKSHOP_ENABLED = env.bool("WORKSHOP_ENABLED", default=False)` in
  `base.py`; when true, `"apps.modules.workshop"` is appended to
  `INSTALLED_APPS`; `config/urls.py` includes
  `path("api/v1/workshop/", include("apps.modules.workshop.urls"))` under
  the same condition; `config/celery.py` adds the pack's beat entries under
  the same condition. `config/settings/test.py` sets it `True`.
  `.env.example` documents `WORKSHOP_ENABLED=false` and every `WORKSHOP_*`
  setting with its default.
- **Kernel-only CI job**: `config/settings/test_kernel_only.py` (test
  settings with `WORKSHOP_ENABLED = False`); a CI job (and `make
  test-kernel-only`) runs `manage.py check`, `manage.py makemigrations
  --check --dry-run` and `pytest --ignore=apps` under it. Removing the
  `apps/` directory entirely must leave this job green (the job's first
  step asserts no kernel file names `apps.modules`, a grep that backs the
  import-linter contract for string references such as `include("…")`
  outside `config/`).
- Turning the pack off later leaves its tables and rows untouched; turning
  it on again restores them. The runbook says so.

### D2 — Data model (branch 1; one migration `0001_initial`)
All three models inherit `WorkspaceScopedModel` + `TimestampedModel`.
- **`WorkshopBuild`**: `title` (≤ 120, owner-editable; the model's
  proposed title on creation, scrubbed to plain text), `created_by` (FK
  user), `current_version` (FK `WorkshopVersion`, nullable,
  `on_delete=PROTECT`), `on_shelf` (bool, default false), `provider_class`
  (`any` | `local`, chosen per build, default `any`), `deleted_at`
  (nullable). Managers: `objects = LiveWorkspaceScopedManager()`,
  `all_objects = WorkspaceScopedManager()`. Index on
  `(workspace, on_shelf, -updated_at)` and on `deleted_at`.
- **`WorkshopVersion`** (immutable): `build` (FK, CASCADE), `number`
  (1..`WORKSHOP_MAX_VERSIONS_PER_BUILD`), `spec` (JSON), `spec_sha256`
  (canonical JSON: sorted keys, no whitespace, `ensure_ascii=False`),
  `origin` (`build` | `change` | `revert`), `parent` (FK self, nullable:
  the version a change/revert started from), `instruction` (the owner's
  text, ≤ `WORKSHOP_MAX_PROMPT_CHARS`; empty for `revert`), `call` (FK
  `WorkshopCall`, nullable; null for `revert`), `part_count`,
  `triangle_count`. Unique `(build, number)`. `save()` refuses an update
  of an existing row and a `QuerySet.update()` path is not offered; a test
  asserts both.
- **`WorkshopCall`**: `build` (FK, required — a new build's row is created,
  without a version, when its first `build` call is requested, so every
  call, failed ones included, lands on that build's receipt; a build whose
  first call failed is listed as "unfinished" and the owner can retry it or
  trash it), `kind` (`classify` | `build` | `change`), `status`
  (`pending` | `running` | `succeeded` | `invalid_output` | `refused` |
  `failed`), `error_code` (closed set, D8), `requested_by` (FK user),
  `request_id` (the originating web request id, ≤ 64), `call_id` (UUID of
  the gateway call's `ModelUsage` rows, nullable until the call is made),
  `prompt_version` (FK, nullable), `instruction` (≤
  `WORKSHOP_MAX_PROMPT_CHARS`), `base_version` (FK `WorkshopVersion`,
  nullable: the version a change applies to), `result_version` (FK,
  nullable), `classified_as` (`new` | `change` | empty), `started_at`,
  `finished_at`. Index on `call_id`, on `(workspace, created_at)` and on
  `(status, created_at)`.
- Retention: `WorkshopCall` rows are kept as long as their build (they are
  the receipt's keys) and deleted with it; their `ModelUsage` rows stay —
  `ModelUsage` is never deleted by a feature.

### D3 — The part stream `friday.workshop/v1` and the validator (branch 1)
The model's build output, the stored `spec`, and the JSON export share one
shape. Every object rejects unknown keys.

```json
{
  "schema": "friday.workshop/v1",
  "title": "Saat mekanizması",
  "units": "mm",
  "parts": [
    {
      "id": "base_plate",
      "kind": "box",
      "params": {"x": 120, "y": 120, "z": 4},
      "parent": null,
      "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
      "material": "brass",
      "label": {"text": "Taban plakası", "anchor": "top"},
      "animation": null
    },
    {
      "id": "hour_gear",
      "kind": "gear",
      "params": {"teeth": 48, "module": 1.0, "thickness": 3, "bore_radius": 2},
      "parent": "base_plate",
      "transform": {"position": [0, 0, 6], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
      "material": "brass",
      "label": {"text": "Akrep dişlisi", "anchor": "center"},
      "animation": {"kind": "rotate", "axis": "z", "rpm": 0.5}
    }
  ]
}
```

- **Top level:** `schema` (exact string), `title` (1..80 chars), `units`
  (exactly `"mm"`), `parts` (1..`WORKSHOP_MAX_PARTS`, default 120).
- **Part ids:** `^[a-z][a-z0-9_]{0,39}$`, unique in the spec.
- **Kinds and params** (all lengths in mm; every number finite; ranges
  inclusive; integer params must be JSON integers, not floats or booleans):

  | kind | params |
  |---|---|
  | `box` | `x`, `y`, `z` ∈ [0.1, 2000] |
  | `cylinder` | `radius` ∈ [0.05, 1000], `height` ∈ [0.1, 2000], `segments` int ∈ [8, 96] (default 32), `bore_radius` ∈ [0, radius) (default 0: solid) |
  | `sphere` | `radius` ∈ [0.05, 1000], `segments` int ∈ [8, 64] (default 24) |
  | `cone` | `radius` ∈ [0.05, 1000], `height` ∈ [0.1, 2000], `segments` int ∈ [8, 96] (default 32) |
  | `torus` | `radius` ∈ [0.1, 1000], `tube` ∈ [0.05, radius), `radial_segments` int ∈ [6, 48], `tubular_segments` int ∈ [8, 128] |
  | `gear` | `teeth` int ∈ [6, 200], `module` ∈ [0.2, 20], `thickness` ∈ [0.1, 500], `bore_radius` ∈ [0, root radius), `pressure_angle` ∈ {14.5, 20} (default 20) |
  | `extrusion` | `profile`: 3..128 points `[x, y]` (each ∈ [-2000, 2000]), a simple polygon (no self-intersection, area ≥ 0.01 mm², orientation normalised by the server), `depth` ∈ [0.1, 2000] |

- **`transform`:** `position` 3 numbers ∈ [-5000, 5000]; `rotation` 3
  numbers in degrees ∈ [-360, 360], Euler order XYZ (the same order as
  three's default); `scale` 3 numbers ∈ [0.01, 100]. All three keys
  required (the server fills nothing in a model output; defaults exist only
  inside `params`).
- **`parent`:** `null` or the id of another part; no cycles; depth ≤
  `WORKSHOP_MAX_DEPTH` (8). A child's transform is relative to its parent.
- **`material`:** one of a closed palette — `steel`, `aluminium`, `brass`,
  `copper`, `gold`, `wood`, `glass`, `rubber`, `plastic_white`,
  `plastic_black`, `plastic_red`, `plastic_blue`, `plastic_green`,
  `plastic_yellow`. The colour, metalness and roughness of each live in the
  frontend's constants; the model never supplies a colour value.
- **`label`:** `null` or `{"text", "anchor"}`; `text` 1..`WORKSHOP_MAX_LABEL_CHARS`
  (60) characters after NFC normalisation; Unicode categories L, N, P, Zs
  and S only (no control, format or private-use characters, no line
  breaks); `anchor` ∈ `center`, `top`, `bottom`, `left`, `right`, `front`,
  `back`. The server resolves the anchor to **a real vertex of that part's
  mesh** (the vertex nearest the anchor point of the part's local bounding
  box), so a label never floats in empty space.
- **`animation`:** `null`, `{"kind": "rotate", "axis": "x"|"y"|"z",
  "rpm": r}` with r ∈ [-120, 120] and |r| ≥ 0.01, or `{"kind":
  "oscillate", "axis": …, "amplitude_deg": ∈ [1, 90], "period_s": ∈ [0.5,
  60]}`. An animation turns the part (and its children) about its own
  origin; nothing else moves.
- **Parsing rules** (the raw model text): at most
  `WORKSHOP_MAX_OUTPUT_BYTES` (96 KiB) before parsing; a single surrounding
  Markdown code fence is stripped, nothing else is "repaired"; `json.loads`
  with `parse_constant` raising (rejects `NaN`, `Infinity`, `-Infinity`)
  and an `object_pairs_hook` that rejects duplicate keys; numbers checked
  with `math.isfinite`; `bool` is rejected wherever a number is expected
  (Python's `True` is an `int`). The stored spec is re-serialised
  canonically and must be ≤ `WORKSHOP_MAX_SPEC_BYTES` (64 KiB).
- **Triangle budget:** the validator computes each part's triangle count
  from its params with the tessellator's formulas (no tessellation needed)
  and refuses a spec over `WORKSHOP_MAX_TRIANGLES` (150 000).
- Any violation → `workshop_invalid_output` with a closed `reason`
  (`parse`, `too_large`, `schema`, `range`, `id`, `parent`, `cycle`,
  `depth`, `label`, `profile`, `triangles`, `patch`) and the JSON path of
  the first problem — **never** the offending value. The invalid text is
  not stored; the call row records the reason; nothing is rendered.
- The validator is pure Python (`spec.py`, no Django import) so the
  geometry, the export and the tests share it. `jsonschema` (already a
  dependency) checks the structure; the semantic checks are code.

### D4 — Patch ops `friday.workshop.patch/v1` (branch 1 applier; branch 2 caller)
```json
{
  "schema": "friday.workshop.patch/v1",
  "title": null,
  "ops": [
    {"op": "update", "id": "hour_gear", "set": {"params": {"teeth": 60, "module": 1.0, "thickness": 3, "bore_radius": 2}}},
    {"op": "add", "part": {"id": "minute_shaft", "kind": "cylinder", "...": "…"}},
    {"op": "remove", "id": "old_spacer", "cascade": false}
  ]
}
```
- `ops`: 0..`WORKSHOP_MAX_PATCH_OPS` (50). `title`: `null` or a new title.
- `add`: a whole part (validated like any part; its id must not exist).
- `update`: `id` must exist; `set` holds whole replacement values for any
  of `params`, `transform`, `parent`, `material`, `label`, `animation`
  (never `id` or `kind`: changing a kind is `remove` + `add`). Replacement
  is per field, not a deep merge, so the result is always fully stated.
- `remove`: `id` must exist; `cascade` is required: `true` removes the
  part's whole subtree, `false` with children present is refused
  (`reason: patch`).
- Ops apply in order to a copy; the **whole result** is then validated by
  D3. Any failure → `workshop_invalid_output`, no version. An empty `ops`
  list with no `title` → `workshop_no_change` (the call still appears on the
  receipt), no version.
- An accepted patch creates version n+1 (`origin=change`, `parent` = the
  base version). If the build's `current_version` moved since the call was
  requested (another tab), the call fails `workshop_stale_base` and nothing
  is applied — the owner re-sends (D7 keeps one call in flight per build,
  so this needs a revert in between).

### D5 — Gateway calls, prompts and the receipt (branch 2; ADR-026 decision 5)
- **Purposes and tiers** (`AI_PURPOSE_TIERS`, `config/settings/base.py`):
  `workshop.classify` → `cheap`, `workshop.change` → `mid`,
  `workshop.build` → `strong`. Set whether or not the pack is enabled
  (strings only; the coverage test scans `apps/`).
- **Prompts:** `friday_workshop_classify`, `friday_workshop_build`,
  `friday_workshop_change` (`PromptTemplate.purpose` = the purpose), each
  with `PromptVersion` 1 whose `content` is read from
  `apps/modules/workshop/prompts/<name>.md` by the pack's data migration
  `0002_prompts_and_budget` (depends on the latest `ai_core` migration),
  `model_params` `{"temperature": 0.2, "response_format": "json"}` where the
  adapter supports it. A new prompt text is a new `PromptVersion` (a later
  migration), never an edit of version 1. The prompt states the schema,
  the closed sets, the caps and "JSON only"; the build prompt includes two
  small worked examples (a gear pair, a box with a lid).
- **Messages:** system = the active prompt version; user = the owner's
  instruction, fenced (`<owner_request>…</owner_request>`, the
  `flows/drafting.py` fence rule: the text cannot close its own fence); for
  a change, the current spec is a second fenced block
  (`<current_spec>…</current_spec>`) marked as data. Nothing else: no
  memory, no core blocks, no retrieval, no conversation history, no tools.
- **Classify** runs only when the owner sends text in `auto` mode **and** a
  build is open. Output `{"intent": "new" | "change"}` only; anything else
  → `workshop_classify_failed` (the UI asks the owner to choose; no build
  or change call is made). With no open build the mode is `new` without a
  classify call; with an explicit mode chosen by the owner there is no
  classify call. The classify call is its own `WorkshopCall` row and is on
  the receipt of the build it led to.
- **Gateway arguments:** `purpose`, `messages`, `actor=owner`,
  `workspace=the build's personal workspace`, `prompt_version=…`,
  `context_report={"workshop": {"build": <id>, "call": <id>, "op":
  <kind>}}`, `budget_session="workshop:<build id>"` (the build row exists
  before its first call, D2), `personal_data` / `local_only` from the build's
  `provider_class` (`local` → both true: only local, personal-data-allowed
  rows, the ADR-023 L2/L3 rules; `any` → both false), and
  `on_usage=` storing the final row's `call_id` (and the usage id) on the
  `WorkshopCall`. The task sets `core.context.request_id_var` to the stored
  originating `request_id` for the duration of the call, so every
  `ModelUsage` row of it carries the owner's web request id.
- **Receipt** (`GET /api/v1/workshop/builds/<id>/receipt`): every
  `ModelUsage` row whose `call_id` is in the build's `WorkshopCall.call_id`
  set (all attempts, failed ones included), grouped per call: kind, status,
  prompt version, provider name, attempts, input/output tokens, latency,
  `estimated_cost`; plus the build total, today's workspace total and the
  caps. Computed from `ModelUsage` only (indexed `call_id`), never from a
  number the pack stores.

### D6 — Caps and refusals (branch 2; ADR-026 decision 6)
Checked in this order, in the service, **before** the task is enqueued and
again in the task before the gateway call (the second check closes the
race between two tabs):
1. `require_owner_web` (else `channel_forbidden` / `owner_required`);
   workspace type personal (else `personal_only`); `core.unattended.current()
   is None` (else `workshop_unattended_denied`).
2. Instruction 1..`WORKSHOP_MAX_PROMPT_CHARS` (2 000) characters, control
   characters stripped (else `workshop_prompt_too_long` / `invalid`).
3. One call in flight per workspace (`pending`/`running`) — else
   `workshop_busy` (409).
4. Per build: receipt total ≥ `WORKSHOP_BUILD_CAP_USD` (0.50) → 
   `workshop_build_cap`. Version count at the cap → `workshop_version_limit`.
5. Per workspace per day (local midnight, `TIME_ZONE`): sum of `ModelUsage`
   over the three purposes and this workspace ≥ `WORKSHOP_DAILY_CAP_USD`
   (2.00), or `WorkshopCall` rows today ≥ `WORKSHOP_CALLS_PER_DAY` (60) →
   `workshop_daily_cap`.
6. The gateway: the `workshop` `AIBudget` row (created once by `0002` from
   `AI_BUDGET_WORKSHOP_MONTHLY_USD` (10), `AI_BUDGET_WORKSHOP_DAILY_USD`
   (2) and `session_limit_usd` = `WORKSHOP_BUILD_CAP_USD`; owner-editable
   in the admin afterwards, never overwritten) plus any other active row
   listing a `workshop.*` purpose. `BudgetExceeded` maps to
   `workshop_build_cap` (window `session`), `workshop_daily_cap` (`daily`)
   or `workshop_budget_exceeded` (`monthly`, or another row).
   `NoProviderAvailable` → `workshop_provider_unavailable`; another
   `GatewayError` → `workshop_provider_error` (status `failed`).
- Caps are validated at boot (`ImproperlyConfigured` outside: build cap
  0.01–10 USD, daily cap 0.01–50 USD, calls/day 1–500, parts 1–500,
  triangles 1 000–500 000, prompt chars 100–8 000).
- **No automatic re-run of a paid call.** The gateway's own retry/fallback
  is the only retry. A `running` call older than
  `WORKSHOP_CALL_TIMEOUT_S` (300) is marked `failed`
  (`workshop_call_lost`) by the pack's minute sweep and never re-dispatched;
  a `pending` call whose dispatch was lost (older than 60 s, never started)
  is re-published once by the same sweep (no model call has been made for
  it yet).

### D7 — API (branch 1 for reads/CRUD; branch 2 for calls, receipt; branch 2b for mesh/exports)
All under `/api/v1/workshop/`; DRF views; every queryset through
`for_actor()` and the personal workspace; 404 for anything outside it.

| Method + path | What | Branch |
|---|---|---|
| `GET status` | `{enabled, workspace, caps, today_spent_usd, calls_today, in_flight_call}` | 1 |
| `GET builds?shelf=1` | builds (live), newest first, paged (50) | 1 |
| `GET builds/<id>` | build + current version summary | 1 |
| `PATCH builds/<id>` | `title`, `on_shelf`, `provider_class` | 1 |
| `POST builds/<id>/trash`, `POST builds/<id>/restore`, `GET builds/trash` | ADR-009 moves (D10) | 1 |
| `GET builds/<id>/versions` | version list (number, origin, created, part/triangle counts, instruction) | 1 |
| `GET builds/<id>/versions/<n>` | the spec | 1 |
| `POST builds/<id>/versions/<n>/revert` | new version copying n (zero model calls) | 1 |
| `POST calls` | `{text, mode: auto|new|change, build?: id}` → 202 `{call}`; enqueues `workshop.tasks.run_call` | 2 |
| `GET calls/<id>` | status, error code/reason, `classified_as`, `result_version` | 2 |
| `GET builds/<id>/receipt` | D5 receipt | 2 |
| `GET builds/<id>/versions/<n>/mesh` | per part: `id`, `positions` (base64 `Float32` LE, local space), `indices` (base64 `Uint32` LE), `label_anchor` (local vertex or null), `bbox`; plus totals. `Cache-Control: private, max-age=31536000, immutable` (versions never change); built on demand, cached in Redis by `spec_sha256` + tessellator version | 2b |
| `GET builds/<id>/versions/<n>/export.stl` | binary STL, world transforms baked; `Content-Disposition: attachment; filename="workshop-<build id prefix>-v<n>.stl"` (never the title) | 2b |
| `GET builds/<id>/versions/<n>/export.json` | the canonical spec; same filename rule (`.json`), `application/json` | 2b |

- Permissions on **every** row of the table: owner web 2xx; `cli`,
  `openai`, `hook`, `mcp` PATs, node secret, node voice token → 401;
  non-owner member, firm member, agent → 403; anonymous → 401; another
  workspace's build/version/call → 404; a company workspace → 403
  `personal_only`. Reads are owner-web only as well (the `media`
  precedent): Workshop has no low-trust channel surface.
- Writes (`PATCH`, trash, restore, revert, `POST calls`) are
  confirm-class in-app rows (ADR-008/009): no `ApprovalRequest`; the UI's
  explicit click is the confirm. `POST calls` spends money; that is what
  the caps (D6) are for.
- Audit (`audit.services.record_audit`, no prompt text, no label text):
  `workshop.build_created`, `workshop.version_created` (`origin`, number),
  `workshop.reverted`, `workshop.trashed`, `workshop.restored`,
  `workshop.purged` (retention), `workshop.exported` (`format`, number),
  `workshop.call_refused` (`code`), `workshop.call_finished` (`kind`,
  `status`, `code`).

### D8 — Error codes (branch 1, extended by branch 2)
`core/error_codes.py` gains a `MODULE_PACK_ERROR_CODES` block (strings
only, no import) included in the exported set, with a Turkish entry for
each in `frontend/src/lib/i18n/tr.ts`: `workshop_disabled`,
`workshop_invalid_output`, `workshop_no_change`, `workshop_stale_base`,
`workshop_classify_failed`, `workshop_build_cap`, `workshop_daily_cap`,
`workshop_budget_exceeded`, `workshop_busy`, `workshop_version_limit`,
`workshop_prompt_too_long`, `workshop_unattended_denied`,
`workshop_provider_unavailable`, `workshop_provider_error`,
`workshop_call_lost`. (`personal_only` already exists.) The kernel-only CI
job still passes `core.tests.test_error_codes` (the block is literal
strings).

### D9 — No execution sinks: the Workshop drill (ADR-026 decision 3)
- **Backend drill** (`apps/modules/workshop/tests/test_drill.py`, branch 1;
  extended in 2 and 2b): an AST scan of every non-test module of the pack
  fails on a call or import of `eval`, `exec`, `compile`, `__import__`,
  `importlib`, `pickle`, `marshal`, `shelve`, `subprocess`, `os.system`,
  `os.popen`, `yaml.load`/`yaml.unsafe_load`, `django.template.Template`,
  `mark_safe`, `format_html`, `SafeString`. A runtime case feeds a mocked
  gateway output whose labels and title hold `<img src=x onerror=alert(1)>`,
  `</script><script>`, `{{7*7}}`, `${7*7}`, `__import__('os').system('id')`
  and a 10 000-character string: the overlong one is refused
  (`label`); the others are stored byte-for-byte as JSON strings, served
  only as `application/json`, and never appear in an audit row, a log
  line, the STL (fixed header) or a filename.
- **Frontend drill** (`src/components/workshop/drill.test.ts`, branch 3):
  a static scan of `src/app/(shell)/workshop/**`,
  `src/components/workshop/**`, `src/lib/workshop/**` and
  `src/app/api/workshop/**` fails on `eval(`, `new Function`, `Function(`,
  `setTimeout(`/`setInterval(` with a string argument,
  `import(` with a non-literal argument, `new Worker`, `Blob(`,
  `URL.createObjectURL` (except the one download helper, allowlisted by
  file and line pattern for `application/octet-stream`/`application/json`
  blobs), `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`,
  `dangerouslySetInnerHTML`, `srcdoc`, `<iframe`. A runtime case renders a
  build whose labels are the hostile strings above and asserts each label's
  `textContent` equals the raw string and the container has **no** `img`,
  `script` or `iframe` element; `globalThis.eval` and `globalThis.Function`
  are wrapped with spies for the render and asserted never called.
- The drill files themselves are excluded from the static scan only by
  exact path.

### D10 — Versions, shelf, trash and retention (branch 1; ADR-026 decisions 7, 9)
- Versions are immutable (D2); revert creates `origin=revert`. The build's
  `current_version` moves to the new version. Reverting to the current
  version is a no-op (`workshop_no_change`, no row).
- The **shelf** is the builds with `on_shelf=true`. Opening one calls only
  the read endpoints (zero gateway calls — a test asserts `ModelUsage`
  count unchanged across shelf → open → mesh → export).
- Trash: `trash` sets `deleted_at` (only when no call is in flight for the
  build); `restore` clears it within `TRASH_RETENTION_DAYS`. A trashed
  build cannot be changed, reverted or exported (404 on the live paths).
- Daily retention task `workshop.tasks.retention` (beat 04:45 local, only
  when enabled): live builds with `on_shelf=false` whose last version
  or call is older than `WORKSHOP_UNSAVED_RETENTION_DAYS` (14) move to the
  trash (unfinished builds included); trashed
  builds older than `TRASH_RETENTION_DAYS` are deleted with their versions
  and calls (`workshop.purged`). No model call; `ModelUsage` rows are never
  deleted.

### D11 — Geometry and exports (branch 2b; ADR-026 decision 4)
- `geometry/` (pure Python, `math` + `struct`): one function per kind
  returning `(positions: list[float], indices: list[int])` in the part's
  local space, centred on its origin (box/sphere/torus centred;
  cylinder/cone/gear/extrusion along +Z from z=0 — documented per kind and
  mirrored by the stage). Gears: an involute tooth profile sampled at a
  fixed number of points per flank, the outline triangulated as a fan to
  the bore ring (star-shaped about the axis, no general triangulation
  needed), then extruded. Extrusions: ear clipping (n ≤ 128). Normals are
  computed by the client (`computeVertexNormals`) and written per facet in
  the STL.
- World transforms: `T · Rz · Ry · Rx · S` composed down the parent
  chain — exactly three's `Object3D` with Euler order `XYZ`. A **golden
  cross-check fixture** (`apps/modules/workshop/tests/fixtures/golden_*.json`
  plus their expected world-space vertex samples) is asserted by pytest
  (Python transforms) and by vitest (three `matrixWorld`) within 1e-4 mm;
  branch 2b writes the fixture, branch 3 consumes it.
- STL: binary, 80-byte header `b"Friday Workshop STL v1"` padded with
  zeros, then triangles with facet normals; one file per version (all parts
  concatenated). Built in memory, size ≤ 50 × `WORKSHOP_MAX_TRIANGLES` + 84
  bytes. Animations are ignored (rest pose).
- JSON export: the canonical stored spec (D3), so a later import can
  validate it unchanged.
- A tessellator version constant (`GEOMETRY_VERSION = 1`) is part of the
  mesh cache key; changing any formula bumps it.

### D12 — The `/workshop` page (branch 3)
- Route `src/app/(shell)/workshop/page.tsx`; added to `src/proxy.ts`'s
  protected list and to `nav.ts` (label "Atölye"), the nav item rendered
  only when `GET /api/workshop/status` answers 200 (cached per session; 404
  means the pack is off). BFF routes under `src/app/api/workshop/…` through
  `bff-proxy`, one per backend endpoint in D7; downloads stream through
  with the backend's headers.
- Layout: **prompt box** (textarea, mode toggle Otomatik / Yeni yapı /
  Bu yapıyı değiştir, "Yalnızca yerel model" switch per build, a send
  button disabled while a call is in flight; polling `GET calls/<id>` every
  1.5 s with backoff to 5 s); **stage**; **part list** (id, kind, material,
  label; click selects and highlights the part); **version timeline**
  (origin icons, instruction excerpt as text, "Bu sürüme dön"); **shelf**
  (saved builds; open, rename, unshelve, trash; a trash tab with restore);
  **cost receipt panel** (per call, totals, caps); **downloads** (STL,
  JSON).
- **Stage** (`src/components/workshop/stage/`): R3F `Canvas` with
  `dpr={[1, 2]}` (pixel ratio capped at 2), `frameloop="demand"` unless an
  animation is playing, orbit controls from
  `three/examples/jsm/controls/OrbitControls.js` wired in a small component,
  camera fitted to the version's bounding box, ACES filmic tone mapping with
  fixed exposure and constant light intensities, materials only from the
  palette (no emissive). **Guard pass** before any geometry reaches
  three: every decoded `Float32` is checked finite (a part with a
  non-finite value is skipped and the stage shows "Parça gösterilemedi"),
  index arrays bounds-checked against the vertex count, total triangles
  re-checked against the cap; colours are clamped to [0, 1] after tone
  mapping (no overbright); WebGL context loss shows a retry button.
  `prefers-reduced-motion` pauses animations by default.
- **Labels:** an HTML overlay positioned by projecting each label's anchor
  vertex (world space) every frame; each label is a React text child
  (never HTML); hidden when the anchor is behind the camera.
- **Teardown / exploded view:** a toggle that moves each top-level part
  (with its subtree) away from the assembly's bounding-box centre along its
  own centre direction by a factor (slider 0–3× of the assembly radius);
  computed on the client from the mesh bboxes; no model call, no new
  version.
- Accessibility: every control keyboard-reachable; the stage has a text
  alternative (the part list); receipt and errors announced in a live
  region; Turkish strings in `tr.ts`.
- Tests (vitest): spec/mesh decoding and the guard (NaN, out-of-range
  index, triangle cap), the golden transform fixture, label rendering as
  text, the drill (D9), timeline revert calls the revert endpoint and never
  `POST calls`, shelf open makes no `POST calls`, receipt totals rendering,
  error-code messages, nav hidden on 404, BFF route permissions
  (unauthenticated → 401 forwarded).

### D13 — Preflight (branch 1 registration point; rows in 1, 2, 2b)
- `ops/extensions.py` (kernel): `register_preflight(name: str, fn)` and
  `registered_preflight()` — a module-level registry; `manage.py
  preflight` runs every registered check after the kernel checks and
  prints them in the same `CheckResult` format. `ops` never imports a pack;
  a pack registers from `AppConfig.ready()`. A kernel test registers a fake
  check and asserts it runs; the kernel-only job proves an empty registry is
  fine.
- `workshop_pack` (state only, no network, no model call): pack enabled
  (when the pack is installed it is, by construction); the three prompt
  templates exist with active versions (else FAIL); the `workshop` budget
  row exists and is active (else WARN: "the gateway caps are gone; only the
  pack's own caps hold"); the three purposes are tiered; caps within range;
  `workshop.tasks.retention` and `workshop.tasks.sweep_calls` registered on
  beat; validator self-test (the golden spec passes, a `NaN` fixture and a
  cycle fixture fail) and tessellator self-test (golden triangle count and
  STL byte length); no call `running` for more than
  `WORKSHOP_CALL_TIMEOUT_S` (else WARN). With the pack off there is no row
  (nothing registered), which is correct.

### D14 — Settings summary (branch 1 adds all; `.env.example` documents all)
`WORKSHOP_ENABLED` (false), `WORKSHOP_BUILD_CAP_USD` (0.50),
`WORKSHOP_DAILY_CAP_USD` (2.00), `WORKSHOP_CALLS_PER_DAY` (60),
`AI_BUDGET_WORKSHOP_MONTHLY_USD` (10), `AI_BUDGET_WORKSHOP_DAILY_USD` (2),
`WORKSHOP_MAX_PARTS` (120), `WORKSHOP_MAX_DEPTH` (8),
`WORKSHOP_MAX_TRIANGLES` (150 000), `WORKSHOP_MAX_SPEC_BYTES` (65 536),
`WORKSHOP_MAX_OUTPUT_BYTES` (98 304), `WORKSHOP_MAX_LABEL_CHARS` (60),
`WORKSHOP_MAX_PATCH_OPS` (50), `WORKSHOP_MAX_PROMPT_CHARS` (2 000),
`WORKSHOP_MAX_VERSIONS_PER_BUILD` (200), `WORKSHOP_CALL_TIMEOUT_S` (300),
`WORKSHOP_UNSAVED_RETENTION_DAYS` (14). Hard ceilings in code (D6); no
secret, no URL, no new key.

## Threat model
- **Assets.** The owner's money (provider spend), the owner's browser
  session (cookies, the DOM, the BFF), the server's CPU/memory, workspace
  isolation, the integrity of saved builds.
- **Attacker-influenced inputs.** Text the owner pastes into the prompt
  box (it may come from anywhere); the model's output (steered by that
  text, or simply wrong); on a change, earlier model output re-sent as the
  current spec. There is no other input: no web fetch, no file, no
  connector, no memory.
- **What they can do.** Make the model return invalid JSON (refused; the
  call still costs and appears on the receipt), a valid but unwanted or
  heavy scene (bounded by the part, depth and triangle caps; revertable),
  hostile label/title text (stored and shown as text), or a misleading
  classification (a new build instead of a change — bounded by the caps,
  and the owner can revert or trash).
- **What they cannot do.** Execute anything in the browser or the server
  (no sink exists, D9), start a call without the owner's click on the web
  (D6), make any unattended path spend (gateway deny + no tool), exceed the
  per-build, per-day or global caps, reach another workspace or a company
  workspace, put text into an STL header, a filename, an audit row or a log
  line, or make Friday contact any host other than the configured model
  provider (no new egress).
- **Residual risks.** (1) Spend on invalid outputs up to the caps (visible
  on the receipt). (2) A valid heavy scene can still be slow on a weak GPU
  (pixel ratio cap, on-demand rendering). (3) The STL is a concatenation of
  solids, not a boolean union; some slicers warn. (4) The owner's prompt is
  sent to a cloud provider unless "Yalnızca yerel model" is on. (5) The
  model may produce plausible but mechanically wrong designs (gear ratios,
  clearances): Workshop is a sketching tool, not CAD; the runbook says so.

## Branches (each reviewed by an independent Sonnet 5 reviewer, APPROVE before merge into `integ/phase-13`)

| # | Branch | Scope | Depends on |
|---|---|---|---|
| 0 | `docs/p7-brief` | This brief, ADR-026 (Proposed), MASTER_PLAN Phase 7 status, the v2-plan §G entry, regenerated `assistant/self_sources.json` | — |
| 1 | `feat/p7-workshop-pack` | D1 (package skeleton, contracts, `WORKSHOP_ENABLED`, kernel-only CI job), D2 models + `0001`, D3 validator, D4 patch applier (pure, no caller yet), D7 read/CRUD/revert/trash endpoints, D8 codes, D9 backend drill, D10, D13 `ops.extensions` + `workshop_pack` (partial), D14 settings + `.env.example`, permission matrix | 0 |
| 2a | `feat/p7-workshop-builder` | D5 (purposes, prompts + budget migration `0002`, classify/build/change, the task + sweep, receipt), D6 caps, D7 `calls` + receipt, preflight rows for prompts/budget/sweep | 1 |
| 2b | `feat/p7-workshop-geometry` | D11 tessellator, transforms, golden fixtures, mesh endpoint + cache, STL/JSON export, tessellator self-test row | 1 (parallel with 2a) |
| 3 | `feat/p7-workshop-ui` | D12 page, stage, guard pass, labels, teardown, timeline, shelf, receipt, downloads, BFF routes, `proxy.ts`/`nav.ts`, `tr.ts`, D9 frontend drill, vitest | 2a, 2b |
| 4 | `chore/p7-closeout` | e2e, runbook, ADR-026 closeout, MASTER_PLAN/§G status | 3 |

**Parallelism.** 2a and 2b touch disjoint files (2a: `builder.py`,
`tasks.py`, `prompts/`, `migrations/0002_*`, `views_calls.py`; 2b:
`geometry/`, `views_export.py`, `tests/fixtures/golden_*`); their shared
files are `urls.py`, `preflight.py` and ADR-026 "As landed" notes, each
edited in separate sections. Each runs in its own worktree with its own
`DJANGO_TEST_DATABASE_NAME`; whichever merges second rebases. 2b adds no
migration.

### 1. `feat/p7-workshop-pack`
Scope as in the table. Acceptance: `lint-imports` shows the four new
contracts kept (and a deliberately added `from apps.modules.workshop import
models` in a kernel module, tried locally, breaks the build); the
kernel-only job is green with the `apps/` directory deleted in a scratch
copy; the validator corpus (≥ 60 cases: every key, every range edge ±1
ulp, `NaN`/`Infinity` at every number position, booleans for numbers,
duplicate keys, unknown keys, cycles, depth 9, profile self-intersection,
triangle overflow, oversize JSON, label control characters) passes;
versions are immutable; trash/restore/retention tests; the permission
matrix (every endpoint × every role and channel in D7); the backend drill.

### 2a. `feat/p7-workshop-builder`
Scope as in the table. Acceptance (mocked gateway via
`ai_core.gateway.get_adapter`, the test-suite network guard on): a build
call creates build + version 1 + one final `ModelUsage` row with
`purpose=workshop.build`, the workspace, the prompt version, the
originating `request_id` and `context_report["workshop"]`; a change creates
version 2 from patch ops; an invalid output (each D3 reason) creates no
version and leaves the build unchanged; classify routes `auto` mode and is
skipped when the mode is explicit or no build is open; every D6 refusal is
tested before the gateway (zero rows) and the gateway's own `BudgetExceeded`
mapping (one `budget_exceeded` row) per window; the receipt equals the sum
of all attempt rows (a retry-then-success fixture with two rows); a
fallback across two providers appears as two lines; inside an
`unattended_run` context with every flows purpose allowed, the service
refuses `workshop_unattended_denied` and the gateway denies the purposes
(zero rows); `tools.registry` lists no workshop tool; the lost-call sweep
never re-runs a started call; the purpose coverage test passes.

### 2b. `feat/p7-workshop-geometry`
Scope as in the table. Acceptance: per kind, triangle counts equal the
validator's formulas; meshes are closed (every edge shared by exactly two
triangles) for every kind and parameter edge; no degenerate triangle
(area > 1e-9 mm²); the golden fixtures' world-space samples; STL header
fixed, length `84 + 50 × triangles`, round-trip parse of the produced file
by a small test reader; JSON export equals the canonical spec; the mesh
endpoint's cache key changes with `GEOMETRY_VERSION`; a 150 000-triangle
spec tessellates in < 2 s on CI (measured, recorded in the ADR note).

### 3. `feat/p7-workshop-ui`
Scope as in the table. Acceptance: vitest green (D12 list, D9 drill); `npm
run lint` and type-check green; the page works against the mocked BFF in
Playwright locally (not a CI e2e until closeout); manual a11y pass with the
`a11y-check` skill recorded in the PR.

### 4. `chore/p7-closeout`
Scope: e2e `backend/apps/modules/workshop/tests/test_workshop_e2e.py`
(mocked gateway only): owner types → classify skipped → build (v1) → change
(v2) → invalid change (no v3, refused on the receipt) → revert to v1 (v3,
zero model calls) → save to shelf → reopen (zero rows) → STL and JSON
export → trash → restore; caps reached in a second build
(`workshop_build_cap`); the kernel-only job green. A Playwright e2e
(`frontend/e2e/workshop.e2e.ts`) against the dev stack with the fake
provider. Runbook `docs/runbooks/workshop.md` (enable/disable, settings and
caps, the first real build, reading the receipt, exporting to a slicer,
limits, preflight row, go/no-go, residual risks, test evidence). ADR-026
"Closeout"; MASTER_PLAN Phase 7 rows and §G entry; review follow-ups of
1–3. Acceptance: e2e green against fakes with the `connect` guard on; every
doc link resolves; full gate green (both CI jobs).

## Tests (every branch)
- **Permission matrix (role × endpoint)** for every endpoint in D7, as
  listed there.
- **Scope (`for_actor()`):** forged ids of another workspace's build,
  version and call → 404; a company workspace → `personal_only`; the
  receipt never sums another workspace's `ModelUsage`.
- **Unattended-deny:** no Workshop purpose in any allowlist; the service
  and the gateway refuse inside a context; no tool, router route, flow
  step kind or MCP tool reaches Workshop.
- **Mockable, no live calls:** the mocked gateway adapter; the network
  guard stays on; any real-LLM test is marked nightly-only (CLAUDE.md rule
  5) — none is planned in this phase.
- **Drill** (D9) on both sides from the branch that adds the code.
- `uv run ruff check . && uv run ruff format --check . && uv run
  lint-imports && uv run pytest`, the kernel-only job, and `vitest` green
  before each merge.

## Owner steps
1. **Review ADR-026** (Proposed) — especially decision 3 (declarative
   builds instead of the sandboxed iframe) and decision 2 (off by default).
2. **Enable:** set `WORKSHOP_ENABLED=true` in `deploy/docker/.env`, run
   migrations (`make migrate`), restart web/worker/beat; `make preflight`
   shows `workshop_pack` PASS.
3. **Check the caps** in `.env` (build 0.50 USD, day 2 USD, month 10 USD by
   default) and the `workshop` budget row in the admin.
4. **The first real build costs money — the owner runs it**, on
   `/workshop`, with a simple request (e.g. "iki dişlili basit bir saat
   mekanizması"), then one change and one revert; reads the receipt.
5. **Slicer check:** open one exported STL in the owner's slicer and note
   whether it accepts it.
6. **Go/no-go** (below) after two weeks of use.

## Deferred (Phase 7b or later)
- **Picture / floor-plan in (vision):** needs a vision-capable gateway
  capability (ADR-023 deferred vision); text inside a picture is data,
  never an instruction.
- **Studio-photo finish** through ADR-023's gated `image.generate` (a
  render of the stage as the reference image; `media` card flow).
- **Voice route** ("Friday, bana bir saat mekanizması tasarla" → open
  `/workshop` with the text prefilled, never submitted). Deferred, not
  included as a cheap proposal-only route: the wake-route table lives in the
  kernel (`assistant`/`voice`), which may not import the pack, so even a
  prefill route needs a kernel registration point for pack-contributed
  routes — that is worth designing once, with picture-in, in 7b. Until
  then the owner opens `/workshop` and types (or dictates into the text
  box).
- Webcam hand tracking; sends to 3D-printing services (external send,
  gate-class); spec import; a pack hook for `purge_trash`; company
  workspaces; sharing; CSG booleans; joints/physics; GLB export; a second
  module pack.

## Go / no-go (owner)
Over two weeks on the owner's install with the pack enabled: at least five
builds, at least three of them changed two or more times; at least 80 % of
`workshop.build`/`workshop.change` calls produce a valid spec on the first
try (`WorkshopCall` statuses); zero invalid output ever rendered (drill
green; no bug report); zero `workshop.*` `ModelUsage` rows without a
matching owner-web `WorkshopCall` (preflight can count them); no cap or
budget overrun (`ai_budget_overrun` stays clean for the `workshop` row);
the median build receipt at or below the owner's comfort figure (the
owner records it); at least one exported STL accepted by the owner's
slicer; the kernel-only CI job green throughout; `workshop_pack` PASS in
`make preflight`. **No-go** options: keep the pack off (one setting), or
re-scope 7b before continuing.

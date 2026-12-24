# ADR-023: Provider Routing v2 and Generated Media

## Status
Proposed 2026-12-06 — drafted with Phase 19 branch 1a
(`feat/p19-attempt-rows`) from the reviewed brief
(`docs/prompts/phase-19-providers-media/brief.md`). This first version
records **decisions 1, 2 and 8** as landed (per-attempt accounting,
locality, the no-live-calls policy) and fixes decisions 3–7 as the brief
states them so the later branches have one place to amend: branch 1b
(`feat/p19-budget-reservations`) lands decisions 3 and 4, branch 2
(`feat/p19-routing-chains`) decisions 5 and 6, branch 3
(`feat/p19-key-pools`) the pool half of decision 6, branch 4
(`feat/p19-image-generate`) decision 7 and branch 5 (`feat/p19-tts-voices`)
the voice half of decision 7. Each records "as landed" notes and deviations
here. Becomes Accepted on the owner's review after the Phase 19 closeout.
Amended 2026-12-06 by branch 1b: decisions 3 and 4 landed (see "As landed
— branch 1b").
Amended 2026-12-06 by branch 2: decision 5 and the chain/hint/cooldown
half of decision 6 landed (see "As landed — branch 2").
Amended 2026-12-06 by branch 3: the key-pool half of decision 6 landed
(see "As landed — branch 3").
Amended 2026-12-06 by branch 4: the image half of decision 7 landed (see
"As landed — branch 4").
Amended 2026-12-10 by branch 5: the voice half of decision 7 landed (see
"As landed — branch 5").
Amended 2026-12-10 by the closeout (`chore/p19-closeout`): every decision
has landed; the e2e, the owner runbook (`docs/runbooks/providers-media.md`)
and the branch-5 review follow-ups are recorded in "Closeout". Still
**Proposed**: becomes Accepted on the owner's review (the go/no-go month in
the runbook is the owner's).
Amended 2026-12-23 by Phase 23 branch 1 (`feat/p23-brain-gateway`):
no-retention routing for OpenRouter rows, one personal-data rule and one
budget over every gateway call (see "As landed — Phase 23 branch 1").
Amended 2026-12-24 by Phase 23 branch 2 (`feat/p23-brain-setup`): the three
OpenRouter brain rows, the owner's consent and trial before personal data, and
the month's spend on screen (see "As landed — Phase 23 branch 2").
Amended 2026-12-24 by Phase 23 branch 7 (`feat/p23-apple-local`; this amendment
is **Proposed**): rows limited to named purposes, and the Mac's own model as a
local row that, after measuring, serves no product purpose yet (see "As landed —
Phase 23 branch 7").

**Implements the ADR-003 amendment of 2026-11-20** ("each attempt is its
own `ModelUsage` row") and corrects the gateway's former "exactly one row
per call" wording. Builds on ADR-003, ADR-004, ADR-005, ADR-009, ADR-010
decision 5 and ADR-015.

## Context
The gateway is the single door for every model call (ADR-003). Before this
ADR it wrote exactly one `ModelUsage` row per gateway call, with attempt
details folded into `context_report["attempts"]` — the opposite of what
the ADR-003 amendment said: a failed primary that billed tokens left no
row of its own. "Local" existed only implicitly (unpriced rows and
`personal_data_allowed`), so the HUD showed OpenRouter traffic (priced at 0)
as local. And nothing structural stopped an implementing agent or a test
from reaching a real provider with the owner's key.

## Decision

1. **One row per provider attempt; one final row per call.** Every adapter
   request — each retry, each fallback, each pre-first-chunk stream
   attempt — writes its own `ModelUsage` row. All rows of one gateway call
   share a `call_id` (UUID; "one gateway call" *is* one `call_id`) and are
   numbered by `attempt` from 1. Exactly one row per call has
   `is_final=True`: the served attempt, or on total failure the last
   attempt. That row alone is returned (`GatewayResult.usage`), passed to
   `on_usage` (still exactly once), linked from `Message.model_usage`, and
   carries `context_report["attempts"]` (the summary list) and
   `context_report["compression"]` (computed once per call). Failed
   attempts carry their own provider, routing reason, error type,
   `context_report["key_slot"]` (an index, never a value), their locality
   for that call and their own cost (0 unless the provider reported one).
   A budget refusal, a no-provider failure and `record_external_usage` are
   one final row each. Each attempt row keeps the `generation_id` its own
   response carried, and a configured-price row with one schedules its own
   cost correction. Rows written before the change are final rows
   (`is_final=True`, `attempt=1`, `call_id` null) — no data rewrite.
   `latency_ms` on every row is the time from the call's start to the end
   of that attempt.

   **Readers split by question:** "how many calls / how many failed"
   counts final rows; "what did it cost / how many tokens" sums every row.
   Landed in 1a: `ai_core.budgets.spent` (all rows), `hud.cost_section`
   (calls and failed calls from final rows, tokens and cost from all),
   `hud._provider_status` (every attempt row, so a failing primary shows
   even when the fallback served; `in_flight`, `lost`,
   `reservation_unavailable` and `invalid_output` join
   `client_disconnect`/`budget_exceeded`/`no_provider` as "not the
   provider's answer"), `voice.usage_receipt` (calls, failed calls and
   per-purpose counts from final rows; tokens and cost from all;
   `audio_seconds` from final rows only, so an audio fallback never doubles
   them), `memory.evals.runner.db_month_spend` / `run_spend` (all rows),
   `memory.evals.runner.compression_totals` (final rows),
   `ai_core.tasks.apply_cost_correction` (the one row id it is given).
   `ops/preflight.py` reads no `ModelUsage` rows in 1a.

2. **Locality.** `ModelProvider.locality` ∈ `local | cloud`, read-only in
   the admin, changed only by the audited `manage.py set_provider_locality
   <name> --local|--cloud` (`ai_core.provider_locality_changed`; `--local`
   refused unless the row passes the rule). One function,
   `ai_core.routing.effective_locality(provider)`, implements the rule and
   is used everywhere — gateway selection (normal and `only_provider`
   pins, so preflight included), the seed,
   the command, preflight and the HUD (the 0020 backfill carries a frozen,
   test-pinned copy, since migrations never import app code): a `fake` row
   is local; any other row
   is local only when declared local **and** its `base_url` host is
   loopback (`127.0.0.0/8`, `::1`, `localhost`) or `host.docker.internal`.
   An empty `base_url` (the vendor's cloud endpoint), any LAN address and
   `.local` mDNS names are cloud. Because `base_url` stays admin-editable
   the rule is re-checked at every call: a row declared local whose host was
   edited to a cloud host counts as cloud from the next call (recorded on
   its rows as `context_report["locality"]`). The backfill is from data,
   never names. `hud.cost_section.local_only` is "no attempt row today —
   final or not — reached an (effectively) cloud row" (a cloud primary that
   failed before a local fallback served still sent the request off the
   Mac); the voice receipt's `local_only` uses the same rule. Locality, not
   cost; the HUD provider list's `local` flag is locality too. In 1a locality changes no
   routing.

3. **Metered rows, ceilings and effective output caps** (branch 1b, as the
   brief's D3/D4 state): a row is metered when it is cloud or priced; every
   metered row needs a ceiling for worst-case estimates; a metered row with
   neither a price nor a ceiling (or with an unknown effective output cap)
   is ineligible for budgeted purposes; reported chat cost is parsed from
   documented-shape fixtures; an opt-in `seed_ai_defaults --fill-ceilings`
   is the upgrade path for existing rows.

4. **Reservations committed before the network** (branch 1b): every
   metered attempt reserves its worst-case estimate on its own database
   alias in autocommit (advisory lock per covering budget, `lock_timeout`
   2 s, never held across the provider call), so a window cannot end over
   its limit across the attempts of one call; the alias down fails closed.
   Residual: a provider-reported or lookup-corrected cost above the
   ceiling-based estimate can still exceed a window by that one call;
   preflight `ai_budget_overrun` grades it separately.

5. **The never-to-cloud rule** (branch 2): L1 (personal data → only
   personal-allowed rows, fail closed) unchanged; L2 — for a personal-data
   call a local primary is never followed by a cloud candidate (declared
   behaviour change: the local → cloud fallback case loses its cloud
   fallback); L3 — `local_only=True` and `AI_LOCAL_ONLY_PURPOSES` admit
   local rows only, primary included, fail closed.

6. **Chains, hints, cooldowns and key pools** (branches 2 and 3): ordered
   per-purpose chains (≤ 4), cost/latency/quality hints, a per-provider
   circuit breaker in the cache, and env-only key pools (`api_key_env_vars`,
   ≤ 8 names under a fixed name rule and denied prefixes — never the vault,
   which is workspace-scoped and which `ai_core` may not import) with 429
   rotation without sleep and `Retry-After` honoured.

7. **`image.generate` and voices** (branches 4 and 5): a gated, budgeted
   image tool in a new kernel app `media` with ADR-009 storage and
   retention (Postgres `BinaryField`, trash, gated purge); extra TTS voices
   as provider rows and a web-only, audited owner voice preference.

8. **No live calls by implementing agents or tests (the implementation
   policy).** Provider request/response shapes come from the providers'
   published documentation as hand-written fixtures (doc URL and date in
   each); live confirmation is an owner step. Enforced, not left to
   discipline:
   - `manage.py preflight` calls cloud provider rows only on the owner's
     opt-in: `FRIDAY_OWNER_PROBE=1` **and** an interactive TTY **and** a
     typed `yes` to a prompt naming the rows and the possible cost
     (`make preflight-owner`). Otherwise each cloud row prints `WARN
     provider:<name>  owner step: cloud call skipped` and nothing is
     called. Local and fake rows are called by default as before;
     `--no-model-calls` keeps its meaning and text. The gate lives only in
     `Command.handle`; `run_preflight()` / `check_providers()` keep their
     defaults for direct callers. `WARN … owner step` rows are never a
     go/no-go failure; the HUD health summary shows more WARNs on an
     install with cloud rows — expected.
   - The test suite's autouse fixture (`backend/conftest.py`) patches
     `socket.socket.connect` / `connect_ex` only (never `getaddrinfo`:
     tests inject resolvers) and refuses every non-loopback destination;
     a refused attempt also fails the test at teardown, so code that
     swallows the error cannot hide a missing mock. Exemptions by marker
     only, never in default CI: `browser_live` and `sandbox_live` tests may
     reach exactly the hosts of their `*_LIVE_URL` env values, and only
     while all of that marker's env values are set. `srt` needs no
     exemption (its suite runs commands in a subprocess; the test process
     opens no socket).
   - The same fixture unsets every name in the fixed, reviewed tuple
     `ai_core.PROVIDER_KEY_ENV_VARS` (every provider-key env var the seed
     reads); a static test and a seeded-rows test keep it complete. Tests
     that need a key set a fake value.

## Consequences
- A fallback is visible: the HUD's provider status shows a failing primary
  even when the call succeeded, and budgets see every attempt's spend.
- Readers must say which question they answer; a new reader of
  `ModelUsage` chooses final rows (calls) or all rows (spend) explicitly.
- Tests asserting `ModelUsage.objects.get()` / `.count()` on a retry or
  fallback path assert per-attempt rows instead; single-success calls are
  unchanged.
- "Local" is one honest, re-checked fact instead of "unpriced".
- The ai_core import contract gains one more narrow operator-command
  exception (`set_provider_locality → audit.services`), the same pattern as
  `set_provider_personal_data`.
- Owner steps stay owner steps: cloud preflight evidence comes from `make
  preflight-owner`, run by the owner on a terminal.

## As landed — branch 1a (`feat/p19-attempt-rows`)
- Migration `ai_core/0020_attempt_rows_and_locality` (the brief reserved
  `0020` for the image budget of branch 4; that migration takes the next
  free number). The backfill uses a frozen private copy of the loopback
  rule (migrations never import app code); a test pins it against
  `ai_core.routing.effective_locality`.
- `seed_ai_defaults` sets locality only on the rows it creates in that run
  (same rule); existing rows are never touched.
- A total failure writes each attempt row as it happens and then promotes
  the last attempt row to final (one update: attempts summary, compression
  block, `is_final=True`) before `on_usage`.

## As landed — branch 1b (`feat/p19-budget-reservations`)
Decisions 3 and 4 as the brief's D3/D4/D10 state them, with these notes:

- **Fields** (migration `ai_core/0021_budget_ceilings_and_output_caps`):
  `ModelProvider.ceiling_input_price_per_mtok`,
  `ceiling_output_price_per_mtok` (nullable) and `max_output_tokens`
  (nullable); every price/ceiling field carries "verify against the
  provider's current price list" help text. `ceiling_price_per_image`
  waits for the image capability (branch 4).
- **Metered / ceilings** (`ai_core.metering`): metered = effectively cloud
  or priced; estimate price = max(configured, ceiling). A metered
  chat/embedding row with neither a non-zero price nor a ceiling, or a chat
  row whose effective output cap is unknown, is removed from the candidates
  of a purpose any active `AIBudget` covers (`{"provider", "skipped":
  "no_ceiling"}` in the attempts summary; `has_eligible_provider` applies
  the same rule). **Audio rows keep their configured prices** and are never
  `no_ceiling`-skipped (D4: audio unchanged); they are still reserved when
  metered.
- **Effective caps** (`adapter.effective_max_output_tokens(params)`, read
  through `ai_core.adapters.effective_max_output_tokens` from the REAL
  adapter class so mocked adapters cannot change the rule): Anthropic →
  caller's `max_tokens` or 1024 (request unchanged); OpenAI-compatible →
  caller's, else the row's `max_output_tokens` (now sent as `max_tokens`
  only when the caller sent none; null = byte-identical request), else
  unknown; the fake adapter → caller's, row's, or 1024 (so priced fake rows
  in tests have a known worst case). Input tokens = ⌈characters / 4⌉ of
  the messages after compression. `params` is never mutated.
- **Reservations** (`ai_core.reservations`): every METERED attempt — each
  retry and each fallback — is reserved before its adapter request on
  `settings.AI_RESERVATION_DB_ALIAS` (default `ai_reservations`, an
  autocommit copy of `default` built by `with_reservation_alias`, MIRROR
  under test, never migrated: `ai_core.db_router`), whether or not a
  budget covers the purpose (so a metered attempt row always commits
  independently of the caller); the advisory locks are taken per covering
  budget only. The reserve insert, the final update and the `finally`
  close all run there; unmetered attempts write on `default` after the
  call as before. A refused candidate → `skipped:budget:<name>`; a lock
  timeout → `skipped:budget_unavailable`; any other database error →
  `skipped:reservation` — none of them sends the request. If no attempt
  was made at all, the one final row (on `default`) is `budget_exceeded`
  (`BudgetExceeded`, `routing_reason="budget:<name>:<window>"`) when a cap
  refused, else `reservation_unavailable` (`GatewayError`, retryable); if
  an earlier attempt failed, its row is promoted to final as in 1a.
  A failed attempt is closed at cost 0 (its reservation released); an
  attempt interrupted by a `BaseException` is closed `unknown`; if the
  closing write itself fails the row stays `in_flight` (the call still
  returns) and the beat closes it.
- **Row contents**: a reserved row keeps `reserved_estimate_usd`; a metered
  chat/embedding row that returned a result carries `cost_source`
  (`provider` from OpenRouter's `usage.cost`, else `configured_price`);
  a cost above the reservation keeps `estimated_cost_before_correction` (the
  reservation), and `correct_usage_cost` (now for chat/embedding rows too,
  writing on the alias) keeps the pre-correction figure as before. Unmetered
  rows' context reports are unchanged. The chat adapter records a response
  `id` as `generation_id` only when it has OpenRouter's `gen-` prefix
  (fixture `ai_core/tests/fixtures/openrouter_chat_completion.json`, read
  from the usage-accounting doc on 2026-12-06; the owner confirms the live
  shape with `manage.py preflight --cost-probe`).
- **Entry check** unchanged ("a spent window refuses before any selection,
  as today", `priced` = any candidate with a configured price); the
  per-attempt reservation is the new, binding check. `budgets.spent` sums
  every row, `in_flight` estimates included.
- **Stale reservations**: beat `ai-close-stale-attempts`
  (`ai_core.tasks.close_stale_attempts`, every 5 min) closes `in_flight`
  rows older than `AI_STALE_ATTEMPT_MINUTES` (20) as `lost` on the alias,
  estimate kept; a lost row becomes its call's final row when the call has
  none. Preflight `ai_in_flight` FAILs past `AI_IN_FLIGHT_ALERT_MINUTES` (60).
- **Upgrade path**: `seed_ai_defaults --fill-ceilings [--dry-run]` (seeds
  nothing else; audited `ai_core.provider_ceilings_filled` with row names,
  values and the budgeted purposes served) uses the one placeholder table
  `ai_core.metering.PLACEHOLDER_PRICES` (a generic conservative ceiling
  for rows the table does not name); the seed applies the same table to
  NEW cloud rows only. The before-deploy owner step and the
  `max_connections` note are in `docs/runbooks/mac-session-handoff.md`
  § A3b. `seed_ai_defaults` joins the narrow `→ audit.services`
  operator-command exception.
- **Preflight** (`check_ai_spend`): `provider_pricing`, `ai_budgets`,
  `ai_in_flight`, `ai_budget_overrun`; `--cost-probe` adds the owner-gated
  `cost_probe` row (same `FRIDAY_OWNER_PROBE` + TTY + `yes` gate as cloud
  rows). **Grading clarification:** the "reservation-time" sum counts each
  metered row at `min(written cost, reserved_estimate_usd)` (else the
  pre-correction figure, else the written cost; `lost` rows at their
  written estimate). A plain sum of reservation estimates would exceed a
  limit legitimately whenever earlier rows closed below their estimates and
  freed room; the capped sum is what the reservation guarantees stays
  within each limit. The grading uses the budgets' current limits.
- **Test wiring and spike**: `docs/prompts/phase-19-providers-media/
  1b-db-spike.md` (MIRROR on Django 5.2.17, `transaction=True` cleanup,
  the teardown `DROP DATABASE` fix — the session finalizer terminates the
  run's other backends before `close_all()`, since a worker thread's
  connection is out of `close_all()`'s reach — `--reuse-db`, two parallel
  runs). Dedicated isolation tests: `ai_core/tests/test_reservations_db.py`.

## As landed — branch 2 (`feat/p19-routing-chains`)
Decision 5 and the chain/hint/cooldown half of decision 6, as the brief's
D5/D6/D10 state them, with these notes:

- **Where.** `ai_core.routing` holds the configuration readers
  (`chain_for`, `hint_for`, `local_only_purpose`, `validate_config`), the
  L2 filter (`drop_cloud_after_local`), the latency p50 query and the
  cooldown; `InferenceGateway._select_providers` is the one place that
  applies them to a call. No new model, migration or business import.
- **Chains are settings, not rows.** `AI_ROUTING_CHAINS` (from
  `AI_ROUTING_CHAINS_JSON`, default `{}`), at most `AI_ROUTING_MAX_CHAIN`
  = 4 names, no duplicates. The owner edits them in env; the brief defers
  a UI/database editor, so the admin shows nothing new. Structure is
  validated at startup (`AiCoreConfig.ready()` raises
  `ImproperlyConfigured`; invalid JSON already fails the settings import);
  "every name an existing row of the purpose's capability" is preflight
  `routing_chains` (a database fact). At call time a chain is defensive:
  unknown or ineligible names are simply not candidates.
- **A chain is walked whole.** With a chain the candidates are the
  chain's eligible rows in the chain's order (eligible = active, keyed,
  L1–L3, `no_ceiling` for budgeted purposes, not cooling down) — every one
  is tried, not the old primary + one cut; `routing_reason="chain:<i>"`
  with `i` the entry's index in the configured chain (so a skipped entry
  stays visible in the numbering). Rows not named in the chain are never
  candidates. Each attempt is its own `ModelUsage` row and each metered
  attempt is reserved first (branch 1b, unchanged), so an exhausted cloud
  budget falls through to an unmetered local entry (`skipped:budget:
  <name>` entries in the final row's attempts summary). A TTS language
  route (`preferred`) on a chained purpose moves to the front of the
  chain's eligible rows only.
- **Hints.** `AI_ROUTING_HINTS` (`AI_ROUTING_HINTS_JSON`) orders a purpose
  **without** a chain, each tier group on its own (tier members first, as
  before), and keeps the primary + one cut: `cost` — unmetered rows first,
  then the cheapest worst-case estimate of one attempt (the 1b estimate),
  a metered row with an unknown worst case (no price/ceiling or no output
  cap) last; `latency` — rows with ≥ 5 successful attempt rows in 24 h by
  their p50 `latency_ms` (Postgres `percentile_cont`), then the rest in
  priority order; `quality` — best tier membership strong > mid > cheap,
  then priority. Primary reason `hint:<kind>`, then `fallback:<n>`. A hint
  on a chained purpose is ignored (preflight WARN).
- **Cooldown.** A retryable adapter failure increments a cache counter
  per provider id; at `AI_PROVIDER_FAILURE_THRESHOLD` (3) consecutive ones
  the provider gets a cooldown key for `AI_PROVIDER_COOLDOWN_SECONDS` (60)
  and the count restarts; a served attempt clears the count. No DB write;
  cache errors are swallowed (the breaker is advisory, a call never fails
  over it). Failures are counted on every call, but the cooldown only
  **skips** providers for purposes with a chain or hint
  (`skipped:cooldown`), so a purpose with neither selects byte for byte as
  before. Pinned (`only_provider`) calls and preflight's "which purposes
  does a row serve" view ignore cooldowns. Without Redis the cache is
  LocMem and cooldowns are per process; preflight `routing_chains:cache`
  WARNs.
- **L2** applies to personal-data calls (audio included) and is decided on
  the full chain/route/tier/hint order **before** cooldowns and before the
  primary + one cut (revised after the branch-2 review): when that order's
  first row — the would-be primary — is effectively local, every cloud row
  is dropped (`skipped:cloud_after_local`). So a local primary that is
  cooling down never promotes a cloud row into its place (the call falls to
  a later local row, or fails closed with `routing_reason="all_cooling"`),
  and in a no-chain order local → cloud → local the second local row
  becomes the fallback instead of being lost to the cut. A cloud primary is
  followed as before (L1 only). The declared change is therefore "a
  personal call whose order starts local never reaches a cloud row". Pinned
  tests: `ai_core/tests/test_routing_chains.py` `test_pinned_a_…`,
  `…_b_…`, `…_c_…`, the `tr` → `openrouter-tts` case and the cooling-primary
  cases (chain and hint).
- **Every candidate cooling.** A non-personal, non-local-only call fails
  open: the cooling rows are tried anyway, reason `all_cooling` (better a
  call to a provider that may have recovered than none). A personal or
  local-only call fails closed (one `no_provider` row, reason
  `all_cooling`), after L1–L3 have already removed every row it may not use.
- **Entry budget check.** "Could this call cost anything?" (`priced`, and
  the audio estimate) is now asked of the candidates the call's own
  selection would try — chain, L1–L3, cooldowns, the cut — not of every
  eligible row; the `no_ceiling` filter is left out of that probe so a
  priced row it skips still makes a spent window refuse (as in 1b). The
  probe writes nothing to the attempts summary and makes no adapter call.
- **L3.** `complete/embed(..., local_only=True)` and
  `AI_LOCAL_ONLY_PURPOSES` (comma list, default empty; also applies to
  STT/TTS purposes) keep only effectively local rows before every ordering,
  pins included; with none the one final row is `no_provider` with
  `routing_reason="local_only_required"`. `has_eligible_provider` takes
  `local_only` too. `generate_image` gets the same argument in branch 4.
- **Preflight** `check_routing` (registered after `ai_spend`):
  `routing_chains:config` FAIL (structure), `routing_chains:<purpose>`
  PASS/FAIL (rows exist with the purpose's capability; rows not callable
  right now are listed), `routing_chains:<purpose>:context` WARN (a later
  entry's known context window, from the optional
  `AI_MODEL_CONTEXT_WINDOWS_JSON` `{model_id: tokens}`, is smaller than the
  first's — compression is sized for the first; with no data nothing is
  claimed), `routing_chains:<purpose>:hint` WARN, `routing_chains:locality:
  <row>` FAIL (declared local, host not loopback), `routing_chains:cooldown`
  WARN (providers cooling now), `routing_chains:cache` WARN (LocMem, only
  when a chain or hint is configured: cooldowns steer nothing else).

## As landed — branch 3 (`feat/p19-key-pools`)
The key-pool half of decision 6, as the brief's D6/D10 state it, with these
notes:

- **Where.** `ai_core.pools` (name rule, slot list, sticky pick, per-slot
  cooldown in the cache); the gateway's one attempt loop
  (`InferenceGateway._attempt_loop`, now also used by the streaming path
  until its first chunk) applies it through a per-provider `_KeyCursor`.
  Migration `ai_core/0022_provider_key_pools`: `ModelProvider.
  api_key_env_vars` (JSON list, default `[]`). No business import.
- **Shape of the pool.** Slot 0 is the row's existing `api_key_env_var`;
  `api_key_env_vars` holds the **extra** names (slots 1..7), at most 8
  slots in all. Slot numbers are positions in that list, so a refused name
  leaves a gap rather than shifting the others. Empty = pool size 1, the
  default; such a row runs exactly the old loop (adapter built with the
  same kwargs, a 429 retried on the one key with backoff, `Retry-After`
  ignored) — no behaviour change without configuration.
- **Name rule** (`ai_core.pools.name_error`):
  `^[A-Z][A-Z0-9_]{0,90}_(API_KEY|KEY)(_[0-9]{1,2})?$` and no denied
  prefix. **Deviation (stricter):** the denylist is the brief's
  (`DJANGO_`, `DATABASE_`, `POSTGRES_`, `REDIS_`, `CELERY_`, `SECRET_`,
  `FRIDAY_CREDENTIAL_KEY`, `AWS_`, `GITHUB_`, `SSH_`, `AGE_`) plus
  `FRIDAY_` (every install-internal name), `NODE_SIGNING_` and `MINIO_` —
  install secrets that also match the suffix rule. Enforced by
  `set_provider_key_pool`, re-checked at every call (a pool name that
  fails it, e.g. written into the database by hand, is never read) and by
  preflight. Slot 0 is the row's long-standing name and is read as before
  (no call-time rule, so existing rows keep working); preflight WARNs when
  a pooled row's slot-0 name is off the rule, and the admin form checks a
  **newly typed** slot-0 name against it.
- **Changed only by** the audited `manage.py set_provider_key_pool <name>
  VAR … | --clear` (`ai_core.provider_key_pool_changed`: previous and
  requested names, pool size, changed/refused — never a value; a refusal
  and a no-op are audited too). The admin shows the list read-only. The
  command joins the narrow `→ audit.services` operator-command exception.
  A name outside the `<slot-0 name>_<n>` convention is accepted with a
  printed note (the test suite does not unset it).
- **Eligibility**: a row is keyed when any usable slot's env var is set
  (`pools.has_key`, also used by preflight's "not configured" rule).
- **Rotation** (pooled rows only): sticky selection = the first set slot
  not cooling. A `rate_limit` writes its attempt row, cools the slot for
  `Retry-After` (adapters parse `retry-after-ms`, then `retry-after` as
  seconds or an HTTP-date; capped at 300 s; absent/invalid → 60 s) and the
  next slot is tried **at once, with a fresh retry budget and no backoff
  sleep**. An `auth_error` cools that slot for 1 h and continues. Other
  retryable errors keep the retry/backoff on the same slot. With no usable
  slot left the call moves to the next provider; a pooled row whose every
  slot is already cooling is skipped without a request or a row
  (`{"provider", "skipped": "key_cooldown"}` in the attempts summary). If
  that leaves no attempt at all, the one final row is `error_type=
  "rate_limit"`, `routing_reason="keys_cooling"`, provider None, and the
  call raises a retryable `GatewayError("rate_limit")`.
- **Accounting**: every slot attempt is its own `ModelUsage` row with
  `context_report["key_slot"]` (the index); a pooled row's attempts-summary
  entries carry `key_slot` too (a pool-size-1 row's entries are unchanged).
  Each metered slot attempt is reserved before its request (branch 1b,
  unchanged): a budget refusal skips the provider without rotating (the
  estimate is the same for every slot). Cost correction looks the
  generation up with the key slot the row recorded.
- **Interaction with the routing cooldown** (branch 2): a pooled row's
  429 that rotated to another slot is a key-level answer and does **not**
  count towards the provider's circuit breaker; a 429 that exhausts the
  pool counts once. Auth errors are non-retryable and never counted (as
  before). Provider cooldowns are evaluated at selection, slot cooldowns at
  the attempt; both live in the cache (per process with LocMem).
- **Pins.** `complete/embed/transcribe/synthesize(..., only_key_slot=n)`
  (requires `only_provider`) pins one slot: no rotation, slot cooldowns
  ignored. `check_providers` pins a **pooled** row to slot 0 (and WARNs,
  calling nothing, when slot 0 itself is unset); a row without a pool is
  called exactly as before.
- **Keys never leave env**: adapters read the slot's value at request time
  (`BaseAdapter._api_key`, `key_slot` passed by `get_adapter` — only when
  non-zero, so pool-size-1 adapters are built as before); exceptions name
  the env var NAME at most; rows, logs and audit rows carry indices and
  names only (tested with distinctive placeholder values).
- **`PROVIDER_KEY_ENV_VARS`** = the slot-0 names (`SLOT0_KEY_ENV_VARS`) plus
  each one's `_1`..`_8` names (`POOL_SLOT_SUFFIXES`), so a full pool in
  either numbering is unset by the test-suite guard; the coverage tests
  check the tuple, the seed's names and every seeded row's slots.
- **Preflight** `check_provider_pools` (registered after `routing`):
  `provider_pools` PASS when no row has a pool; else per slot
  `provider_pools:<row>:<slot>` PASS (set) / WARN (unset, cooling after a
  rate limit, cooling after an auth error "check the key") / FAIL (a name
  the rule refuses — never read); `provider_pools:<row>` FAIL for a
  malformed pool; `provider_pools:cache` WARN on LocMem. `--pool-calls`
  adds `pool_call:<row>:<slot>` — one pinned call per set slot of every
  pooled row — under the same `FRIDAY_OWNER_PROBE=1` + TTY + `yes` gate as
  cloud rows **whatever the row's locality** (it spends money per slot);
  otherwise each is `WARN … owner step`, and `--no-model-calls` prints
  `pool_calls  skipped (--no-model-calls)`.
- **Fixture**: `ai_core/tests/fixtures/rate_limit_429.json` — hand-written
  429 shapes (RFC 9110 `Retry-After`; Anthropic, OpenAI-compatible and
  OpenRouter rate-limit docs cited in its header), not captured live; the
  owner's `--pool-calls` is the live confirmation.

## Branch 3 review follow-ups (landed with branch 4)
The approved key-pool review's minor findings, fixed in their own commit:

- **Name rule uses `fullmatch`.** `re.match` with `$` accepted a name
  ending in a newline (`"OPENAI_API_KEY\n"`); `ai_core.pools.name_error`
  now uses `NAME_PATTERN.fullmatch`, so such a name is malformed (refused by
  the command and preflight, never read at call time).
- **Denied prefixes gain `CODEX_` and `HARNESS_`** (the harness's own
  credentials, e.g. `CODEX_API_KEY`, `HARNESS_*`: keys of an external CLI,
  never of a provider row). `VOICE_` is deliberately **not** denied:
  `VOICE_API_KEY` is itself the local speech rows' slot-0 name (a
  placeholder), so `VOICE_API_KEY_2` stays a valid pool name.
- **A 429 or auth error mid-stream cools the slot.** After the first chunk
  the error is still terminal for that stream (no mid-stream retry, the
  final row carries it), but on a pooled row it now cools the served slot
  (`Retry-After` / 1 h, as in the attempt loop), so the next call starts on
  another key. A row without a pool, a pinned slot and non-rotating errors
  cool nothing.

## As landed — branch 4 (`feat/p19-image-generate`)
The image half of decision 7, as the brief's D7/D10 state it, with these
notes:

- **Gateway.** `ModelProvider.Capability.IMAGE`, `price_per_image` and
  `ceiling_price_per_image` (part of `is_priced` / metered); migration
  `ai_core/0023_image_capability_and_budget` (the brief's `0020` was taken by
  1a) also creates the `image` AIBudget (`image.generate`, 3 USD/month, 0.5
  USD/day; created once, owner edits win; a test keeps it equal to
  `seed_ai_defaults`). `BaseAdapter.generate_image` →
  `ImageAdapterResult`; `InferenceGateway.generate_image(purpose, prompt, *,
  params, actor, workspace, personal_data, local_only, budget_session,
  only_provider, only_key_slot, on_usage)` runs the same attempt loop as
  `embed()` -- one row per attempt, one final row, L1-L3, chains, hints,
  cooldowns, key pools, and a reservation per METERED attempt at
  max(`price_per_image`, `ceiling_price_per_image`) x n. A metered image row
  with neither is `no_ceiling`-skipped while a budget covers the purpose.
  `n = 1` and `size` in `IMAGE_SIZES` are enforced (`ValueError` otherwise).
  Rows carry the size, the count and the prompt's LENGTH, never its text.
  `image.generate` joins `AI_UNTIERED_PURPOSES`,
  `COMPRESSION_NOT_APPLICABLE`, `metering.purpose_capability` and the
  purpose-coverage scan (`generate_image` in `GATEWAY_CALLS`).
- **Deviation: no entry estimate for images.** Like chat, the entry check
  only refuses a window that is already spent; the per-attempt reservation
  is the binding check. (An entry estimate of the dearest candidate -- the
  audio rule -- would refuse a call whose cloud row does not fit before its
  free local row could serve it; with the reservation, the cloud row is
  skipped `budget:image` and the local row serves.)
- **Output checks** (`ai_core.images`, stdlib only, used by the gateway and
  again by `media` before storing and before serving): PNG (signature, IHDR
  first, every chunk's length and CRC walked to an IEND ending at the last
  byte), JPEG (FFD8, a SOFn before the first SOS, FFD9 last), WebP (RIFF size
  = len - 8, `WEBP`, a VP8/VP8L/VP8X first chunk; an animated VP8X refused);
  ≤ `IMAGE_MAX_BYTES`, each side 256-2048, actual dimensions recorded.
  A served attempt whose output fails is the call's **final** row with
  `error_type="invalid_output"` and its cost kept (the provider was paid);
  `GatewayError("invalid_output")` is raised and nothing falls back (the
  output, not the provider's availability, failed).
- **Adapters.** The fake returns a deterministic solid-colour PNG at the
  requested size. The OpenAI-compatible adapter posts `{model, prompt, n,
  size, response_format: "b64_json"}` to `{base_url}/images/generations`
  (the OpenAI shape a local server answers), or to the path
  `IMAGE_ENDPOINT_PATHS` names for a row. **Deviation (documented shape):**
  OpenRouter documents image generation at `POST /api/v1/images` (same
  request/response shape, `usage.cost` in USD), not `/images/generations`;
  `openrouter-image` uses that path. A URL-only answer is refused (Friday
  never fetches a provider-chosen URL). Fixtures:
  `ai_core/tests/fixtures/openai_images_generation.json` and
  `openrouter_images.json` (doc URLs, read 2026-12-06), parsed tolerantly.
- **Rows** (`seed_ai_defaults`, created once): `fake-image-local`,
  `image-local` (only with `IMAGE_LOCAL_API_KEY`, the `VOICE_API_KEY`
  pattern; loopback host, local, personal-allowed, cost 0) and
  `openrouter-image` (disabled, cloud, not personal-allowed, placeholder
  ceiling 0.20 USD/image from `metering.PLACEHOLDER_PRICES`).
- **The `media` kernel app.** `ImageJob` (one per approved card; run once,
  a lost worker → `unknown_outcome`/`worker_lost`) and `GeneratedImage`
  (Postgres `BinaryField`, `content_type`, actual `width`/`height`, `size`,
  `sha256`, provider, cost, `kept`, `deleted_at`; live/all managers; every
  non-serving queryset `.defer("image")`, pinned by a query-capture test).
  Import contracts: `media` may import core, workspaces, audit, ai_core and
  `tools.registry` only (every other `tools` module named as forbidden);
  only `tools.purge` (the `image_ids` key) and `ops` import it; it joined
  every kernel-wide list. `accounts` is not forbidden (the brief does not
  list it; `media` does not import it).
- **The tool `image_generate`** (the `code_run` pattern): `request_origins`
  `{human, flow}`, `request_channels` `{web, system}`, owner-only
  `authorize_decision`, personal workspace only, `deny_if_unattended` for the
  run (a flow only proposes). Refused before a card: invalid or invisible
  characters in the prompt (the `code_run` rule), another workspace kind or
  person, no eligible row for the class (`no_provider`), storage at the cap
  (`storage_full`), `IMAGE_MAX_PER_DAY` images today (`daily_limit`; checked
  again when the job runs, like the storage cap). The card's summary
  (candidates, estimate, budget left, storage) is computed live from the
  snapshot. **Deviation (narrower):** `media` cannot see a conversation's
  personal-data flag (it may not import `assistant`), so the chat router's
  draft serializer offers only `prompt` and `size` -- a chat card is always
  `local` (`personal_data=True`, `local_only=True`); `any` is chosen only on
  the `/media` form (a person on the web, no source conversation) or as a
  flow literal. No draft check is registered (`tools.home_ports` is outside
  the allowed imports; the serializer and `precheck_request` refuse).
- **Execution.** `media.tasks.run_image_job` → `image_generate.run`:
  `generate_image("image.generate", prompt, personal_data=local,
  local_only=local)`; `BudgetExceeded` → `budget_exceeded`,
  `NoProviderAvailable` → `no_provider`, `invalid_output`, other gateway
  errors → `provider_error`; nothing is stored on failure. Results reach the
  owner on the card (`describe_execution`: status, outcome, image id, size,
  provider, cost) and `/media` only.
- **Serving.** `GET /api/v1/media/images/<id>` (owner, web, personal
  workspace; trashed images too, so the trash view can show them): bytes
  re-checked, `Content-Type` from the signature, `nosniff`,
  `Content-Security-Policy: default-src 'none'; sandbox`, `inline`,
  `private, no-store`; through the BFF, which checks the signature against
  the declared type and the 8 MB cap again.
- **ADR-009.** Trash/restore/keep over the web (owner); `purge_trash` gains
  `image_ids` (count `image_count`, rows shown by sha256); the daily
  `media.tasks.retention` beat moves un-kept images past
  `IMAGE_RETENTION_DAYS` to the trash (`media.image_expired`) and purges
  trashed ones past `TRASH_RETENTION_DAYS`. A restored image already past
  its retention window is marked `kept`, so the next sweep does not move it
  straight back. Audit: `media.image_requested/generated/failed/trashed/
  restored/purged/expired` with ids, size, sha256, provider, cost and closed
  codes -- never the prompt or the bytes.
- **Preflight** `check_image`: `image_rows`, `image_budget`, `image_beat`,
  `image_storage`; `check_providers` round-trips a local image row and never
  calls a cloud one (`WARN owner step: cloud image call needs
  --image-calls`); `--image-calls` adds `image_call:<row>` under the same
  `FRIDAY_OWNER_PROBE=1` + TTY + `yes` gate.
- **Repo hygiene.** The root `.gitignore` ignored every `media/` directory
  (a Django upload-dir habit); it now ignores `/media/` at the root only, so
  `backend/media/` and the frontend's `/media` are source.
- **Runbook** `docs/runbooks/providers-media-images.md`: candidate local
  servers with their licences and model licences, the enabling steps and
  the owner's record tables (nothing installed or downloaded by the agent).

## As landed — branch 5 (`feat/p19-tts-voices`)
The voice half of decision 7, as the brief's D8/D10 state it, with these
notes:

- **Catalogue rows.** `ModelProvider.tts_language` (migration
  `ai_core/0024_provider_tts_language`; backfilled from the model id's Piper
  locale -- `…piper-tr_TR-…` → `tr` -- by a frozen copy of
  `ai_core.voices.tts_language_of`, pinned by a test; "" = any language,
  e.g. the fake and cloud rows). `VOICE_TTS_EXTRA_VOICES` (`<lang>:<model
  id>`, comma list) makes `seed_ai_defaults` create one `voice-tts-<slug>`
  row per entry on the `VOICE_BASE_URL` server: local (the seed's locality
  rule), personal-data-allowed, cost 0, priority 7+, created once.
  **Deviation (narrower):** like the base local speech rows, extra voice
  rows are seeded only while `VOICE_API_KEY` is set (without it they would
  be keyless and never selected). Malformed entries, duplicates and the base
  rows' names are dropped (preflight names them). `OPENROUTER_TTS_VOICES`
  is the closed voice-id list for `openrouter-tts` (default: the current
  `OPENROUTER_TTS_VOICE`); every other row speaks its one voice (voice id
  ""). Nothing is downloaded; runbook `voice-setup.md` §2a holds the owner's
  pull step and a licence table.
- **Gateway.** `synthesize(..., preference={"provider", "voice"})`: the
  order is preference, route, then the rest -- only rows already eligible
  (L1, L3, the chain, `no_ceiling`) can move to the front, so a preference
  never widens the set; an ineligible one falls to the route. Reason
  `preference:<lang>`; `context_report["tts_preference"]` names the row.
  The preferred voice id goes to the preferred row only. L2 applies to the
  resulting order: a local preferred voice is never followed by a cloud
  row; a cloud preference (only possible after the owner's d2 toggle) is
  followed as before. No preference = byte-identical selection to the route
  (pinned). `InferenceGateway.eligible_providers(purpose, capability)` lists
  every row a call could use (L1/L3/chain/`no_ceiling`, no cut, cooldowns
  ignored) -- what the catalogue offers.
- **`voice.VoicePreference`** (workspace, language → provider row NAME +
  optional voice id; unique per workspace and language; no free text). Read
  by `voice.services.synthesize_sentence` from the conversation's own
  workspace only -- web and live node voice alike -- so a company
  conversation never uses the personal choice. A voice id no longer on the
  row's list is dropped at the call.
- **API** (`voice.views`), all owner + **web session only**, personal
  workspace only (`?workspace=` through `for_actor()`; a company workspace
  403 `personal_only`, another person's 404):
  `GET /api/v1/voice/voices` (per language: eligible rows that speak it with
  label, locality, metered flag, `price_per_mchar`, voice ids, routed flag,
  and the current preference with an `eligible` flag);
  `PUT /api/v1/voice/preferences` `{language, provider, voice}` (empty
  `provider` clears; 400 `not_eligible` / `unknown_voice` /
  `unknown_language`); `POST /api/v1/voice/voices/preview` `{language,
  provider?, voice?}` → `audio/wav` of `VOICE_PREVIEW_TEXTS[language]`
  (never client text), one `voice.tts` call pinned to the row
  (`only_provider`), budgeted (budget session `voice-preview:<workspace>`)
  and throttled (`voice_preview` 10/min; `voice_settings` 60/min for the
  other two). **Deviation (authentication):** the three routes use the
  default (web session) authentication rather than the voice routes'
  injected PAT/node-voice authenticators, so a PAT or the node voice token
  is refused by authentication (401) and `node_voice` still reaches exactly
  the Phase 11 D4 views (preflight `voice_live_channel` unchanged); every
  other principal is a 403 (`IsWebChannel` + `IsOwner`, then
  `require_owner_web` in the service).
- **Audit.** One named event, `voice.preference_changed` (language, row
  name, voice id, the previous row and voice id; never audio or text),
  written by `voice.preferences` only when the choice changes (a no-op
  writes nothing). The voice import contract's comment records it; `audit`
  was never on that contract's forbidden list (`lint-imports` green, no
  exemption). Utterances stay unaudited (pinned by a test).
- **Preflight** `voice_catalogue` (in `check_voice_config`, read-only):
  WARN for a malformed `VOICE_TTS_EXTRA_VOICES` entry, an entry without its
  row or with an ineligible row or a language without a route, and a
  preference naming a missing/ineligible row, a row speaking another
  language or a voice id off its list -- the route serves meanwhile. `ops`
  reads `VoicePreference` through the app registry (`voice` stays a leaf).
- **UI** `/settings/voice` (`VoiceSettings`): per language a select of the
  offered rows (plus "route default"), a preview button and a stale-choice
  notice; linked from `/voice`.

## Branch 4 review follow-ups (landed with branch 5)
The approved image review's minor findings, fixed in their own commit:

- **A billed answer the adapter refuses keeps its cost and is terminal.**
  The OpenAI-compatible adapter used to RAISE `invalid_output` for a 200
  carrying only a `url`, invalid base64 or an image over the cap -- an
  `AdapterError`, so the attempt row was written at cost 0 and the call fell
  back to the next row, unlike the gateway's own rule for a served image that
  fails `ai_core.images` (final row, cost kept, no fallback). Now the adapter
  reads the cost, generation id and tokens first and returns
  `ImageAdapterResult(images=[], refusal=<url_only | not_base64 | too_large>)`;
  the gateway treats a refusal exactly like a failed check: the call's final
  `invalid_output` row (`context_report["invalid_output"]` = the code) with
  the reported cost (`cost_source="provider"`), else the configured
  `price_per_image` (`configured_price`), and `GatewayError("invalid_output")`
  with no fallback. Non-JSON and empty-`data` answers stay `provider_error`.
- **The image response is streamed with a running byte count.** The body is
  read with `httpx`'s streaming API; reading stops as soon as it passes the
  cap (4/3 x `IMAGE_MAX_BYTES` + 64 KiB of JSON framing), and a declared
  `Content-Length` over the cap is refused before any byte is read -- an
  oversized response is never buffered whole. Such an answer is a
  `too_large` refusal (billed: configured cost, no fallback).
- **PNG needs image data, JPEG needs scan data.** `ai_core.images` refuses a
  PNG with no non-empty `IDAT` chunk before `IEND`, and a JPEG whose scan
  header runs straight into `FFD9` (no entropy-coded data), both
  `truncated`.
- **A smuggled `provider_class` in a chat draft stays local.** An end-to-end
  test drives `assistant.services.draft_tool_payload` with a router answer
  carrying `provider_class: "any"` while an eligible cloud image row is first
  by priority: the draft serializer drops it, the card is `local`, the job
  runs `local_only` + personal and the cloud row is never called. (The test
  lives in `media/tests/`; the media contract gains the test-only ignore
  `media.tests.test_draft_local_only -> assistant.**`.)

## Branch 1b review follow-ups (landed with branch 2)
The approved 1b review's minor findings, fixed in their own commit:

- **`provider_pricing` on a priced row with no output cap.**
  `--fill-ceilings` never touches a row that already has a price or
  ceiling, so the FAIL/WARN for such a row now says "unknown output cap
  (max_output_tokens is empty)" and points at the admin (`set
  max_output_tokens on this row in the admin … or accept the reroute`)
  instead of the `--fill-ceilings` hint, which stays on unpriced rows only.
- **Unbudgeted purposes fall back to reserving on `default`** (a narrow,
  recorded deviation from D4's "every write to a metered attempt row goes
  through the reservation connection"). When the alias's reserve step is
  unavailable and **no active budget covers the purpose**, the attempt is
  no longer skipped: its `in_flight` row is written on `default` inside a
  savepoint (no advisory lock, no `lock_timeout` — there is no cap to
  protect, and a `SET LOCAL` would outlive the savepoint in the caller's
  transaction), marked `context_report["reservation_db"] = "default"`, and
  closed there. The case that motivated it: a caller's open atomic block
  created the workspace/user the row points at, which the alias's
  connection cannot see (the FK check fails), so every metered attempt of
  that call used to be skipped. Such a row shares the caller's transaction
  — the caller's rollback removes it (no row is left `in_flight`, and no
  budget relies on it). The alias is still tried first, and a **budgeted**
  purpose still fails closed (`skipped:reservation` /
  `budget_unavailable`, then `reservation_unavailable`).
  **Accepted gap, stated plainly:** if the caller rolls back after the
  provider call was really made (and billed), that attempt's `ModelUsage`
  row is lost with the rollback — a spend-**reporting** gap (the HUD, the
  receipts and a later budget's view of history miss that call), never a
  budget bypass: no active budget covers the purpose, so no cap relied on
  the row. It is accepted because the alternative was worse (the attempt
  skipped outright — the call failing for every caller that creates its
  workspace in the same transaction) and because the alias is tried first,
  so the gap needs both an unavailable alias and a caller rollback. Each
  use of this path logs one content-free warning (`ai_core: metered attempt
  for unbudgeted purpose <purpose> reserved on default …`: the purpose
  label only, no content, no key) so the owner can see how often it
  happens; covering the purpose with a budget removes the path entirely.
- **`prod.py` refuses `AI_RESERVATION_DB_ALIAS` empty or `default`**
  (`ImproperlyConfigured` at import): the test-settings override must never
  reach production.
- **The test-session finalizer** terminates other backends only after
  `SELECT current_database()` shows a test database — a `test_` prefix or
  exactly the connection's TEST NAME (`DJANGO_TEST_DATABASE_NAME`) — never
  a development or production one (`conftest.is_test_database`).
- **Metered cloud audio priced at 0 in an exhausted window.** Audio rows
  keep their configured prices (no ceiling fields), but an effectively
  cloud audio row is still metered and therefore reserved. A reservation is
  refused whenever a covering window is already at or over its limit
  (`spent >= limit`), whatever the estimate — so in an exhausted `audio`
  window such a row is skipped (`skipped:budget:<name>`) even at a
  configured price of 0 (e.g. an OpenRouter row that reports its own cost),
  and the call falls to a local row or ends `budget_exceeded`. The entry
  check alone would not refuse it (it sees no configured price).
- **`--fill-ceilings` writes its audit row only when it filled at least one
  row**; a run that changes nothing prints "nothing filled" and records
  nothing.

## Closeout (`chore/p19-closeout`)
- **E2e** `backend/ops/tests/test_providers_media_e2e.py`: the real
  OpenAI-compatible adapter over an `httpx.MockTransport` (no network,
  placeholder keys) for chain fallback with per-attempt rows and cooldown,
  429 pool rotation without the backoff sleep, L2 (a personal call never
  falls from a local to a cloud row, with or without a chain), an exhausted
  budget falling through a chain to the unmetered local entry; the image
  card lifecycle over the web (approve → stored → trash → restore →
  `purge_trash`), and a picked voice used by the next voice turn.
- **`AI_BUDGET_OVERRUN_SINCE`** is the owner's: the day branch 1b was
  deployed on the install (never earlier — windows before it predate
  reservations). Documented in both `.env.example` files and the runbook;
  preflight `ai_budget_overrun` names the runbook while it is unset and
  WARNs while the date is in the future (previously a future date passed an
  unstarted month).
- **Branch 5 review follow-ups.** `languages()` and `voice_ids_for()` (with
  `OPENROUTER_TTS_ROW`) moved to `ai_core.voices`; `voice.preferences`,
  `voice.services` and `ops` preflight share them (`ops` still never
  imports `voice`). `preview()` refuses a `voice` without a `provider` with
  `unknown_voice`, as `set_preference` does. `voice_catalogue` WARNs on a
  saved preference whose language no longer has a route.
- **Runbook** `docs/runbooks/providers-media.md` gathers every owner step
  (before deploying 1b, prices/ceilings/output caps, chains, pools, probes,
  images, voices, budgets, retention, `max_connections`, preflight rows,
  the monthly go/no-go table, the drill, residual risks);
  `providers-media-images.md` now points to its § 6.

## As landed — Phase 23 branch 1 (`feat/p23-brain-gateway`)

Brief: `docs/prompts/phase-23-awakening/brief.md`, decisions D1–D3.

### D1 — no retention, on every OpenRouter chat and embedding request
- `ai_core/upstreams.py` decides from the row's `base_url`: host
  `openrouter.ai` or a real subdomain, as parsed by the HTTP client that
  connects (`httpx`: case, port, user info, IDNA dots and a root dot
  handled; `openrouter.ai.example.com` is another host). An empty `base_url`
  is judged by the environment variable the SDK itself falls back to.
- Those requests (sync, stream, embeddings) always carry `provider =
  {"zdr": true, "data_collection": "deny"}`, plus `only` when the row names
  `upstream_providers`. There is no setting that removes it.
  `require_parameters` is not sent. Requests to every other host are
  byte-identical to before (tested on the raw body).
- `ModelProvider.upstream_providers` (migration 0027): a list of at most 10
  slugs, read-only in the admin, changed by `manage.py
  set_provider_upstreams <row> <slug>… | --clear` (audited
  `ai_core.provider_upstreams_set`, a list refused for an existing row
  included; malformed input and an unknown name write no row). A malformed stored
  list sends nothing (`invalid_request`): dropping the restriction would
  widen where the request may go.
- The Anthropic adapter cannot send the object, so it refuses a row that
  points at OpenRouter.
- The upstream an answer names goes to `context_report["upstream"]`
  (cleaned, at most 40 characters). The field is not documented for every
  answer, so several spellings are read and its absence is normal.
- `embed()` reads a reported `usage.cost`, like chat.
- OpenRouter's 402 (no credit) and 404 (no endpoint matches the
  restrictions) are `provider_error`, not retried on the same row.

### D2 — one answer to "may this row receive personal data?"
- `upstreams.personal_data_gap()`: the owner's flag, and for an OpenRouter
  row also: it is chat or embedding and `upstream_providers` is not empty.
  Used by the gateway's eligibility check (every call, never cached),
  preflight and the HUD's provider row. `set_provider_personal_data --allow`
  uses the part that does not depend on the flag and refuses with its
  reason, changing nothing (`--activate` included), audited.
- OpenRouter audio and image rows can therefore never receive personal
  data, even with the flag set by hand in the database. Speech is always
  personal data, so `openrouter-stt`/`openrouter-tts` cannot serve; this
  withdraws the "after the owner's toggle" path of ADR-011 decision 4 for
  OpenRouter. Audio rows on another host stay the owner's decision.

### D3 — `total_monthly`
- `budgets.covers(budget, purpose)` / `covered_rows()` are the one coverage
  rule. `["*"]` covers every gateway purpose, including one added tomorrow,
  except exactly `harness.discovery`, `harness.implementation` and
  `harness.review` (external CLI runs with their own keys and caps). A
  budget that names one of the three still covers it.
  `metering.purpose_capability` now uses the same three names instead of a
  prefix, so the harness summaries (gateway calls) are reported as chat.
- The row is created once by migration 0028 and by `seed_ai_defaults`
  (`AI_BUDGET_TOTAL_MONTHLY_USD`, default 10) and never overwritten. An
  empty or unusable value means 10, never "no limit", unlike the other
  budget seeds. `manage.py set_total_budget <usd>` changes it (audited
  `ai_core.total_budget_set`), recreates a deleted row and puts a
  switched-off or narrowed one back in force. 0 stops every paid call.
- A metered row with neither price nor ceiling serves nothing while the
  total is active (before: only for budgeted purposes).
- **Guards that ask for a purpose's own cap ignore `["*"]`.**
  `budgets.named_budgets_for()` serves the preflight rows `voice_budget`,
  `voice_eval_budget`, `learning_budget`, `trust_check` and the seeded-AI rows
  (`proactive_digest`, `skills_ai`, `intents_ai`, `flows_ai`), and
  `voice_eval`'s refusal to start. With `budgets_for()` the total would have
  satisfied all of them, so a missing narrow budget would go unnoticed and
  one purpose could spend the whole month. Enforcement (the entry check, the
  reservation, the price-or-ceiling rule) keeps using `budgets_for()`, as do
  the places that predict it (Workshop, attachments, image candidates) and
  `ai_budgets`. Checks of one budget row by name (`image_budget`, Workshop's
  row, `learning_eval`) were never affected.
- **The entry check treats a `["*"]` budget differently in one case.** It
  refuses a call in a spent window as soon as *some* candidate has a price.
  With a budget over every purpose, that would have stopped local chat at
  the end of the month whenever a paid fallback was configured. So a `["*"]`
  budget does not refuse a call whose **first** candidate is free (local or
  fake, unpriced); if that row fails, the per-attempt reservation refuses the
  paid one. A call whose first candidate is metered is refused at entry, even
  with a local fallback behind it. Budgets that name their purposes behave
  exactly as before.

### Call sites and the reservation fallback
The "reserved on `default`" fallback of branch 1b applies only to a purpose
no active budget covers, so it is off while the total is active. A metered
call then fails closed (`reservation_unavailable`, nothing sent) when its
caller's open transaction created the workspace, user or provider row it
points at, or holds `FOR UPDATE` on one of them. Every caller of the gateway
was traced, statically (call graph from each `complete`, `embed`,
`transcribe`, `synthesize` and `generate_image` call up to its Celery task,
view or command) and by recording the transactions open at each gateway call
while the assistant, memory, knowledge, proactive, skills, voice, agents,
harness, integrations, hud, media, attachments and flows suites ran:

- **One call runs inside an open transaction:** `proactive.runs.compose_digest`
  → `proactive.digest`. Its schedule, workspace and owner were committed
  long before and it locks none of them, so its reservation is unaffected.
  It keeps a database transaction open during the model call, as before.
- **A flow poll reads a tool inside its transaction** (`flows.polling.poll`),
  but under an unattended context with no allowed purpose, so a model call
  there is denied before any reservation. Runs it starts are dispatched
  after the commit. Event handlers (`core.events`) also run in a
  transaction and only write bookkeeping rows.
- **No call site creates its workspace or user in the same transaction, and
  none holds `FOR UPDATE` on them during the call.** The callers that do
  lock the workspace (reflection, delegate start, voice session open,
  consolidation, MCP proposals) commit first or make no model call. Agent
  steps, harness jobs, image jobs and Workshop calls lock their own job
  row, which a usage row does not reference, and release it before calling.
  Node-action prechecks (the trust check) run before the card's
  transaction. `ATOMIC_REQUESTS` is off.
- No production code had to change. A new call site of that shape fails
  closed rather than overspending. `ai_core/tests/test_reservations_db.py`
  covers it on two real connections: uncommitted workspace (sync and
  stream), `FOR UPDATE` holder, the digest's shape (served), and two
  concurrent calls of different purposes against one total.

## As landed — Phase 23 branch 2 (`feat/p23-brain-setup`)

Brief: `docs/prompts/phase-23-awakening/brief.md`, decisions D4–D7 and D9.
Runbook: `docs/runbooks/friday-brain.md`.

### D4, D7 — three rows, switched on by a passed trial
- `ai_core/brain.py` holds the rows of the brief's table and every rule without
  a side effect; `manage.py setup_brain` does the work. **Active and allowed
  personal data means: listed, consented and tried.** Rows are created inactive;
  a row is active without personal data only while its own trial runs, and any
  ending of that call other than success (an interrupt included) switches it off.
- Order: the limit, the rows, the probes, the public no-retention list, the key's
  own limit, the typed `evet`, the trial, then the permission. A row that passed
  is not tried again unless the key changed (`--new-key`). A changed model, host,
  key name or upstream list switches the row off until a new trial; a changed
  price, priority or tier is only corrected.
- **Stricter than the brief on `safety_retention`:** every listed endpoint of the
  model on an allowed upstream must say `false`, not one of them, because a
  request may reach any of them. A missing or unreadable value counts as `true`.
  Endpoints on other upstreams are ignored (never reached).
- The list and `GET /key` are read by `ai_core/openrouter.py`: one fixed host, no
  redirect, no proxy from the environment, a deadline and size caps, the key in
  one header of one request, errors that are a code and nothing else. They are
  not model calls and write no `ModelUsage`.
- The trial is one `ops.preflight` call per row through the gateway, pinned. The
  embedding row's real width is stored; the two paraphrases must be closer to
  each other than either is to the third sentence. An answer that names an
  upstream outside the row's list fails. OpenRouter documents no upstream name on
  plain answers or embeddings, so an answer without one passes: the request itself
  carried `only`, `zdr` and `data_collection: deny`, OpenRouter's documented
  filter. The command then says that the name was not reported.
- `--check` changes one thing: an unlisted row loses `personal_data_allowed` (it
  stays active for non-personal calls). An unreadable list changes nothing.
- Without a terminal there is no consent, so no trial and no permission.

### Private stays on the Mac
The brief says private memories never go to a cloud model. Memories and documents
already kept to that, but `private` episodes (vault notes, sensitive
repositories) were sent with `personal_data=True` only, which meant "local" as
long as no cloud row could have that flag. Now `memory.episode_extraction`,
`memory.consolidation` with its dedupe embedding, and the owner's private eval
cases are `local_only` as soon as one item is private. Private episodes get
extraction jobs of their own, and consolidation (with reconciliation) takes
private candidates in a batch of their own, so they never hold back calendar
ones. Without a local model private items wait and are never sent; **when the
episode retention ends (30 days, 14 in a firm workspace) they expire unlearned.**
ADR-012 decision 11 is amended.

A file kept from the cloud keeps its whole conversation local: ADR-028
decision 6, amended.

### Model profiles
`ai_core/profiles.py`, read by the OpenAI-compatible adapter for OpenRouter rows
only; every other host gets the same bytes as before. Both Claude models refuse
sampling parameters, so `temperature` is dropped. Both think before they answer
unless told otherwise, and the thinking counts towards `max_tokens`:
- **Haiku 5.5:** `reasoning: {"enabled": false}`. The caller's limit is the text.
- **Sonnet 5.6** cannot stop thinking: `reasoning: {"effort": "low"}` and 2,048
  tokens on top of the caller's limit, because that figure means visible text.
  The larger figure goes through `effective_max_output_tokens`, so estimates and
  reservations cover all that the request permits. The row's own cap (4,096)
  means visible text as well.

`reasoning` travels next to `provider`, never instead of it. Reasoning text is
never read. An answer without text that ended at the limit is the error
`empty_answer`; its tokens and cost are recorded.

### Refusals
OpenRouter's documented refusals become `reason` codes (`no_credit`, `key_limit`,
`no_route`, `upstream_trouble`), also when the error arrives in an HTTP 200 body
or inside a stream. The trial, the chat and the usage row's report name the
reason; the vendor's own text is kept nowhere. Embedding requests on OpenRouter
rows ask for `encoding_format: "float"`.

### D5 — dead local rows
A local chat or embedding row is dead when its server cannot be connected to (a
certificate problem is not that; the command says that a closed server may only
need to be opened first) or
its `/models` does not name the model (`name` and `name:latest` are the same).
A slow server, an error status or an unknown shape is left alone. No key is sent.
The same `evet` switches dead rows off; they keep their personal-data flag, and
the command prints how to bring each one back.

### D6 — the key
`deploy/host/friday_brain.py`, on top of `friday_start.py` (imported, not
copied). A key with a quote, backslash or backtick is refused as well: no real key
has one, and it would need escaping in the env file. If the key is written twice
in the file, the last entry (the one Compose uses) is set and the earlier ones are
removed. An `OPENROUTER_API_KEY` in the shell's environment is ignored, with a
note: Compose would prefer it over the file. Enter keeps the key and does not
force a recreation. `OPENROUTER_API_KEY=  # note` counts as no key.
A new key sets `brain_trial_pending` in the state file until every listed row was
tried with it (`setup_brain` exits 0, or 3 when some failed), so a run that stopped
in between tries them all the next time and a failing model does not repeat the
others' trials. A row that was connected keeps its place when its new trial meets a
429, a timeout or a 5xx.
With a kept key `web` is not restarted; if migrations are waiting, the command
stops and names `make friday`. A check that itself fails is said as such, with the
cause in `start.log`.

### D9 — the month and the brain on screen
- `GET /api/v1/hud/brain` (owner's web session only; reads rows, asks no
  provider): `month` against `total_monthly`, or null while it is off, and
  `brain`: `connected`, `restricted` (no personal data), `other` (another cloud
  row or the fake model answers), `local` (only models on this Mac; whether they
  run is not known without asking) or `none`. Only `none` is called a missing
  brain; `local` gets a quiet line that only a model on this Mac may answer, here
  and in preflight, and a local model that times out gets its own words. The spent
  amount is rounded down, so the full limit is shown only once it is reached.
- The chat's `error` event names the refusing budget (`budget`), so that a
  narrower limit is not called the monthly one.
- Preflight row `brain`: WARN when not or only partly connected, with the fake
  provider on, or when the last look at the list found a gap; FAIL when connected
  rows have no key or no monthly limit.

### Not verified before the owner's first run
OpenRouter's real answers: the envelope and fields of `GET /key`, whether an
upstream name is reported at all, the exact error bodies, and how both Claude
models behave with the profile above.

## As landed — Phase 23 branch 7 (`feat/p23-apple-local`, D13) — Proposed

### Rows limited to named purposes
`ModelProvider.allowed_purposes` (JSON list; empty = every purpose, as before;
migration 0029 changes no existing row). `ai_core.purposes.serves()` is the one
rule, applied in `_eligible_providers` before every ordering. Pins, chains, tiers,
hints, voice choices and the budget's entry check all start from that list, so a
limited row is neither primary nor fallback for anything else, and it is never the
local primary that makes L2 drop the cloud rows. A malformed list serves nothing.
`chat` is never listed.

The admin shows the field read-only. `manage.py set_provider_purposes <row>
<purpose…> | --clear` changes it and writes `ai_core.provider_purposes_set`,
also for a refused request. It refuses a purpose the settings do not name and one
of another capability. Preflight `routing_chains` fails a chain entry whose row
may not serve the purpose.

### The Mac's own model
`node/friday-model` is a small Swift program over Apple's FoundationModels
(macOS 27), on-device model only: `PrivateCloudComputeLanguageModel`, which runs on
Apple's servers, is not used, and a test keeps its name out of the sources.

- OpenAI-compatible chat without streaming (only `chat` and `chat.document`
  stream, and neither is ever served here). No tools, images or JSON mode.
- Bound to 127.0.0.1:8007; containers use `host.docker.internal`. Every path needs
  the token. The Host header must name this server (DNS rebinding), and requests
  from a browser page are refused.
- Limits: 256 KB per request, 8 connections, one model call at a time (429 for the
  next), 45 seconds per answer, 2,048 output tokens. The log has status, code,
  token counts and milliseconds, never text.
- A refusal or guardrail stop is HTTP 422, for the gateway `error_type` `refused`:
  final for this row, never an answer. A call without personal data goes on to the
  cloud row; one with personal data fails (L2).
- The model sometimes declines in ordinary words instead of an error. The helper
  also compares short answers with a list of such phrases. That is a heuristic and
  not complete.

The seed creates the row `apple-local` only when its token exists: inactive,
local, no personal data, no tier, `allowed_purposes = ["ops.preflight"]`. For this
model the code is stricter than the row: it serves only `APPLE_LOCAL_PURPOSES`
(`ai_core/purposes.py`), an empty list means nothing, and a renamed or second row
with the same key name is held to the same rule. A purpose is added to that set in
a reviewed change, together with its measurement here.

The helper is off by default. With `FRIDAY_START_APPLE_MODEL=true`, `make friday`
builds and starts it and `make friday-stop` stops it
(`docs/runbooks/friday-start.md`).

### Measurement, 2026-12-24
Mac with an M3 and 8 GB, macOS 27.3. State `available`, Turkish supported, context
8,192 tokens for prompt and answer together. Three rounds through the helper, with
the seeded prompts, the product's own parsers and invented Turkish text. No cloud
call and no judge model. "Usable" means the parser accepted the answer and it was
right.

| Purpose | Answers | Usable | What went wrong | Median |
|---|---|---|---|---|
| `router.intent` | 72 | 43 (60 %) | general questions became `knowledge_query`, statements became tasks; `tool_name` left out | 0.5 s |
| `router.task_draft` | 36 | 1 (3 %) | JSON inside a code fence, which the parser refuses. Without the fence about 6 in 10 are right; "today", "the day after tomorrow", "next week" and weekdays are missed | 0.7 s |
| `memory.extraction` | 30 | 17 (57 %) | never once "nothing to keep": a greeting became a memory, or an invalid type (0 of 9) | 1.2 s |
| `proactive.digest` | 24 | 18 pass the number check (75 %) | read by hand, 8 of those 18 state something false (calendar entries called approvals); others repeat the instructions | 1.2 s |

- First answer after a pause: 2.1–3.6 s.
- 17,000 characters were summarised in 5.5 s; 51,000 are refused (`context_full`)
  after 8 s.
- **Memory:** about 1.8 GB more wired memory while it answers, given back within
  15 seconds after the last call. Swap grew by 0.3–0.6 GB. The waiting helper itself
  uses 2 MB.
- **Refusals:** none in the 162 answers above. The plain request "Yarın annemi
  aramayı hatırlat." with a short system prompt was declined 2 times out of 6.

**Decision: none yet.** No purpose qualifies, so `APPLE_LOCAL_PURPOSES` holds only
the owner's own check (`ops.preflight`). Speed is good enough and correctness is
not. A wrong intent, date or memory costs the owner more than the fraction of a
cent it saves. Memory is a second reason on 8 GB next to Docker.

What could change it, each to be measured again: Apple's guided generation (it
would settle the JSON shape, not the wrong intents; in a first probe it invented an
exchange rate), prompts written for a small model, or a newer model with macOS. A
purpose should reach at least 95 % usable answers on a larger set before it is
proposed. The limit is small: 8 to 24 cases per purpose, one Mac, one day. For the
intent prompt the tool list that the product adds was left out.

### Known limits
- While the helper does not run, another program of the same user could listen on
  port 8007 and would receive the token and the text of a call, as with the speech
  server. The row is inactive, and only the owner's check may use it.
- The tests use a stand-in for the model and run on a Mac only
  (`make friday-model-test`), not in CI.

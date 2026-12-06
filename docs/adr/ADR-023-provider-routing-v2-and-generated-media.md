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

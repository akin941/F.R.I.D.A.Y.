# Phase 19 — Providers and media (brief)

Status: written 2026-12-06 after Phase 18 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 19); revised the same
day after an independent review (REVISE: 7 major, 9 minor; baseline
confirmed) and again after its re-review (REVISE: the reservation
connection design, the test-database wiring, the upgrade path for existing
rows and an airtight no-live-calls rule). Integration branch: `integ/phase-13`. Not started; every branch
below is reviewed by an independent Sonnet reviewer (APPROVE) before it
merges. Everything stays on this Mac: no new sidecar is required, no new
published port, no new listener. A local image server, if the owner runs
one, is a host process on loopback like the speech server
(`docs/runbooks/voice-setup.md`), chosen and installed by the owner; cloud
providers stay opt-in by an env key **and** an owner step, exactly as
today. ADR-023 (Proposed) lands with branch 1a.

Status (2026-12-10): **Complete.** All seven branches are merged (or, for
the closeout, proposed for merge) on `integ/phase-13` after independent
review: 1a `feat/p19-attempt-rows` (merge `1601b417`: one `ModelUsage` row
per attempt with `call_id`/`is_final`, locality with the selection-time
loopback re-check, the no-live-calls guard and owner-opt-in preflight),
1b `feat/p19-budget-reservations` (`e7f619bc`: metered rows, ceilings,
effective output caps, reservations on the `ai_reservations` alias,
`--fill-ceilings`, `--cost-probe`, `provider_pricing`/`ai_budgets`/
`ai_in_flight`/`ai_budget_overrun`), 2 `feat/p19-routing-chains`
(`0e1e29e9`: chains, hints, cooldowns, L2/L3), 3 `feat/p19-key-pools`
(`5fa8794a`: env-only pools, 429 rotation without sleep), 4
`feat/p19-image-generate` (`f2c3ba34`: the `media` app, gated
`image_generate`, `/media`, ADR-009 trash and retention), 5
`feat/p19-tts-voices` (`9910bd14`: extra voices, `VoicePreference`,
preview, `/settings/voice`) and 6 `chore/p19-closeout` (the cross-app e2e
`ops/tests/test_providers_media_e2e.py` over the real OpenAI-compatible
adapter and an `httpx.MockTransport`; `AI_BUDGET_OVERRUN_SINCE` documented
as the owner's deploy date, a future date WARNs; the branch-5 review minors
— shared `ai_core.voices.languages`/`voice_ids_for`, the preview's
`unknown_voice` rule, `voice_catalogue` on a route-less preference;
runbook `docs/runbooks/providers-media.md`, into which the branch-4 image
page is folded). Deferred: unchanged (see Deferred below). The go/no-go
month, every price/ceiling, pool key, cloud row, live probe and local
server or model remain the owner's steps.

**Implementation policy (this phase).** Implementing agents make **no real
network call with the owner's keys** and **download or run no server
binary or model**. Provider request/response shapes come from the
providers' published documentation, written down as hand-made fixtures
(each fixture's header cites the doc URL and the date it was read) and
parsed tolerantly (unknown fields ignored, a missing cost field falls back
to the configured/ceiling price). Live confirmation is an **owner step**
(`manage.py preflight --cost-probe`, `--image-calls`, or a documented
manual `curl`) whose result is recorded in the runbook; fixtures are
updated from it in a later, separately reviewed commit.

This is made airtight in branch 1a, not left to discipline:
- **Preflight: cloud model calls become owner opt-in.** Today `manage.py
  preflight` makes one real pinned gateway call per configured provider
  unless `--no-model-calls` is passed (`ops/management/commands/
  preflight.py:34`, `:40`; `check_providers` `ops/preflight.py:493`;
  `make preflight`, `Makefile:249`, passes `$(PREFLIGHT_ARGS)`). After 1a:
  - Pinned calls to rows whose `effective_locality` (D3) is **local** —
    the fake rows, Ollama, the speech server, `image-local` — stay **on by
    default**, exactly as today (they cost nothing and leave the Mac).
    `ops/tests/test_preflight.py` (`:801`, `:818`, `:849` expect PASS rows
    from the fake providers) keeps passing unchanged.
  - Pinned calls to **cloud** rows, and every new probe flag
    (`--cost-probe`, `--image-calls`, `--pool-calls`), run only when
    `FRIDAY_OWNER_PROBE=1` is set **and** the command runs on an
    interactive TTY **and** the owner types `yes` to a prompt naming the
    rows and the possible cost. Otherwise each such row prints
    `WARN  provider:<name>  owner step: cloud call skipped` and nothing is
    called.
  - `--no-model-calls` keeps its meaning (no model call at all, local
    included) and its exact text `skipped (--no-model-calls)`
    (asserted at `test_preflight.py:832`).
  - The gate lives **only in `Command.handle`** (it computes the allowed
    set and passes it in); `run_preflight()` / `check_providers()` keep
    their signatures and defaults for their other callers and tests (a new
    optional `allow_cloud_calls` argument defaults to today's behaviour
    when they are called directly, and only `handle` narrows it).
  - `Makefile`: `make preflight` unchanged (cloud rows skipped as owner
    steps); new `make preflight-owner` runs `$(COMPOSE) exec -it -e
    FRIDAY_OWNER_PROBE=1 web uv run python manage.py preflight
    $(PREFLIGHT_ARGS)` (interactive, so the `yes` prompt works).
  - **`WARN … owner step` rows are not failures** for any go/no-go: a
    phase's go/no-go that needs a cloud row's PASS names `make
    preflight-owner` explicitly. The HUD health summary (`hud/services.py
    :243` `_preflight`, the last run's pass/fail/warn counts) will show
    more WARNs after 1a on an install with cloud rows — expected; the
    closeout runbook says so.
  - Runbooks updated by branch 1a: `docs/runbooks/voice-setup.md` and
    `docs/runbooks/mac-session-handoff.md` (they cite provider rows,
    including OpenRouter, as preflight evidence → `make preflight-owner`
    for cloud rows), and a one-line note in every runbook whose owner
    steps run `manage.py preflight` (flows, learning-memory, n8n-connector,
    channels, claude-code-hooks, friday-node, skills, home-server-setup,
    live-voice, proactive, memory-eval, agent-tools, learning-v2,
    connectors-catalogue, harness-drivers) that cloud rows now need
    `make preflight-owner`. Agents and CI run `make preflight` /
    `--no-model-calls` only.
- **A test-suite network guard.** An autouse fixture in
  `backend/conftest.py` patches `socket.socket.connect` and
  `socket.socket.connect_ex` only (not `getaddrinfo`: tests inject their
  own resolvers, e.g. the SSRF guards' fake DNS) and refuses every
  non-loopback destination, so a missing mock fails the test instead of
  reaching a provider. Today there are only per-service guards (e.g.
  `_no_telegram_network`, `backend/conftest.py:21`). No Postgres entry is
  needed: psycopg talks through libpq's C sockets, not Python's. Redis in
  tests is LocMem; a configured compose Redis host is allowlisted by name
  if a test settings change ever needs it. **Exemptions by marker only,
  never in default CI:** tests marked `browser_live` (only when
  `BROWSER_LIVE_URL`/`_TOKEN` and `EGRESS_PROXY_LIVE_URL`/`_TOKEN` are
  set), `sandbox_live` (only when `CODE_RUNNER_LIVE_URL`/`_TOKEN` are
  set) and `srt` (only when selected with `-m srt` and the `srt` binary
  is present) (markers declared in `backend/pyproject.toml:73`–`:81`) may
  connect to their configured hosts; without those env values the guard
  applies as usual (and the suites skip as today). A test proves the guard
  fires and that an unmarked test cannot use an exemption.
- **Tests run without provider keys.** The same autouse fixture unsets
  (`monkeypatch.delenv`) a fixed, reviewed tuple
  `ai_core.PROVIDER_KEY_ENV_VARS`: every env var name `seed_ai_defaults`
  reads for a provider key (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
  `NVIDIA_API_KEY`, `DEEPSEEK_API_KEY`, `OLLAMA_API_KEY`, `VOICE_API_KEY`,
  `OPENROUTER_API_KEY`, and from Phase 19 `IMAGE_LOCAL_API_KEY`) — no
  regex. A static test checks that every `api_key_env_var` the seed writes
  is in the tuple, and a DB test checks every seeded `ModelProvider`
  row's names (slot 0 and pool slots) are covered. Tests that need a key
  set a fake value with `monkeypatch.setenv`.

## Goal
Make the single gateway door sturdier and more honest without widening it:
a purpose can name an ordered fallback chain (primary → secondary → …), a
provider can carry a small pool of the owner's own keys that rotates on a
429, and routing can prefer cost, latency or quality — while **every
provider attempt is its own `ModelUsage` row**, budgets hold **across** the
attempts of one call (no window ends a month over its limit), and a
personal-data or local-only call **never** falls back from a local provider
to a cloud one. On top of that door: `image.generate` (a local model first,
OpenRouter only when the owner enables it) as a gated tool with its own
monthly budget and ADR-009 storage semantics, and more TTS voices the owner
can pick and preview.

## Baseline (verified against the code)
- **The gateway already has a fallback — of two, decided by priority.**
  `ai_core/gateway.py:767` `_select_providers` returns `eligible[:2]`
  (`:818`, `:838`): "primary + one fallback". Order is `priority`, then
  `name` (`_eligible_providers` `:694`); a tier from
  `settings.AI_PURPOSE_TIERS` (`config/settings/base.py:574`) only
  **reorders** — tier members first, then everything else by priority
  (`:825`–`:836`), so the fallback of a tiered purpose can be a row from
  another tier. `routing_reason` is `tier:<name>` / `priority` /
  `fallback:<n>` / `only_provider` / `pinned` / `route:<lang>`
  (`ai_core/models.py:207`, max 50 chars). `preferred` (TTS language
  routes, `:814`) and `only_provider` (preflight pin, `:806`) are the only
  other selection inputs. There is no per-purpose chain, no cost/latency/
  quality hint and no circuit breaker. Untiered purposes are listed in
  `AI_UNTIERED_PURPOSES` (`base.py:646`; speech, embeddings, external CLI,
  `ops.preflight`); `ai_core/tests/test_purpose_coverage.py:19`
  `GATEWAY_CALLS` statically checks every `purpose=` literal passed to
  `complete/embed/transcribe/synthesize/record_external_usage`.
- **Surprise — one `ModelUsage` row per call, not per attempt.** The
  gateway's contract (`gateway.py:3`–`:6`) is "exactly ONE ModelUsage row
  per gateway call … retry-then-success, fallback … included. Attempt
  details go into `context_report["attempts"]`" — written once by `_record`
  (`:1121`, `:1148`) with the **served** provider; the attempt list holds
  only `{provider, attempt, error_type}` (`_attempt_entry` `:1114`). The
  ADR-003 amendment of 2026-11-20 says the opposite ("each attempt is its
  own `ModelUsage` row recording the served provider and model",
  `docs/adr/ADR-003-ai-gateway-single-door.md:44`–`:47`), and the plan
  calls it the "existing rule". It was never implemented: a failed primary
  that billed tokens (a timeout after generation, a partial stream) leaves
  no row of its own. 130 test sites assert `ModelUsage.objects.get()` /
  `.count()`; most are single-success calls and stay valid, but every
  fallback/retry test (e.g. `ai_core/tests/test_gateway.py:178`) changes.
  `assistant.Message.model_usage` is a `OneToOneField`
  (`assistant/models.py:150`) — it must stay the final row. The audio path
  stores `generation_id` on the row it writes for the served attempt and
  schedules `correct_usage_cost` for that row id (`gateway.py:587`–`:606`).
- **Every `ModelUsage` reader outside `ai_core`** (the D2 audit list):
  `hud/services.py:166` `cost_section` (calls, failed calls, tokens, cost,
  `local_only` `:184`); `hud/services.py:188` `_provider_status` (last row
  per provider, excluding `_NOT_PROVIDER_FAILURES` `:85` =
  `client_disconnect`, `budget_exceeded`, `no_provider`); `hud` usage rows
  `:340`; `voice/services.py:269` `usage_receipt` (calls, failed calls,
  per-purpose call counts, `audio_seconds` summed from `context_report`,
  tokens, cost); `memory/evals/runner.py:104` `db_month_spend`, `:108`
  `run_spend` (cost), `:175` `compression_totals` (sums each row's
  `context_report["compression"]` pre/post tokens and applied calls);
  `ai_core/budgets.py:77` `spent`; `ai_core/tasks.py:31`
  `apply_cost_correction`; plus `ops/preflight.py` rows that read usage
  through the ORM.
- **Retries and 429.** `AI_MAX_RETRIES` 2 and `AI_RETRY_BACKOFF_SECONDS`
  0.5 (`base.py:562`); each provider is tried `max_retries + 1` times with
  a sleep (`gateway.py:869`–`:877`; same loop in `embed` `:317`, audio
  `_run_audio` `:567`, stream first-chunk `:949`). A 429 is
  `AdapterError("rate_limit", retryable=True)`
  (`ai_core/adapters/openai_compat.py:43`, `anthropic.py:15`), so today a
  429 sleeps and retries **the same key** three times before falling back.
  `Retry-After` is not read. Once a stream has yielded, errors are terminal
  (`:1025`–`:1032`).
- **Output caps differ per adapter.** The Anthropic adapter always sends
  `max_tokens`, defaulting to `DEFAULT_MAX_TOKENS = 1024`
  (`adapters/anthropic.py:7`, `:47`); the OpenAI-compatible adapter sends
  `max_tokens` only when the caller passed it (`openai_compat.py:95`–`:100`)
  — so most OpenAI-compatible calls have no output cap at all, and a
  worst-case cost is unknowable for them today.
- **Keys are one env var per row; there are no pools.**
  `ModelProvider.api_key_env_var` (`ai_core/models.py:34`, the env var's
  *name*); `BaseAdapter._api_key` (`adapters/base.py:103`) reads it; a row
  is eligible only when that env var is non-empty (`gateway.py:708`; local
  rows use non-secret placeholders such as `OLLAMA_API_KEY`,
  `VOICE_API_KEY`). **The credential vault cannot hold provider keys:**
  `connectors.credentials` (Fernet via `core.crypto`, `FRIDAY_CREDENTIAL_KEY`
  `base.py:1652`) stores `connectors.Credential` rows that are
  workspace-scoped, personal-workspace-only and bound to one connector
  manifest (`connectors/models.py:401`, `credential_value(workspace,
  connector, name)` `connectors/credentials.py:286`), and the import
  contract "ai_core must not import business apps"
  (`backend/pyproject.toml:200`) forbids `ai_core → connectors`. Provider
  keys are install-wide and stay in env (v2-d7's key is env too).
- **The cache is per process without Redis.** `CACHES` is `RedisCache`
  only when `REDIS_CACHE_URL`/`REDIS_URL` is set, else `LocMemCache`
  (`base.py:250`–`:266`; tests always LocMem) — a cooldown kept in the
  cache is shared across web and worker only with Redis.
- **There is no `ProviderConfig`.** The provider table is
  `ai_core.ModelProvider` (`models.py:7`): `provider_type`
  anthropic/openai_compatible/fake, `capability` chat/embedding/stt/tts
  (no image), `model_id`, `base_url` (admin-editable), `priority`,
  `is_active`, token prices, `price_per_audio_second`, `price_per_mchar`,
  `personal_data_allowed` (`:49`, changed only by the audited `manage.py
  set_provider_personal_data`, read-only in the admin). Tiers are
  `ModelTier` rows (`:78`); `DEFAULT_PROVIDER_TIERS`
  (`seed_ai_defaults.py:734`): ollama-local/nvidia-nim/deepseek cheap,
  openai-primary mid, anthropic-primary mid+strong. There is **no locality
  field**: "local" is implied only by `personal_data_allowed` and the
  seed comments.
- **Surprise — most cloud chat rows are unpriced, so budgets cannot see
  them.** Only `anthropic-primary` is seeded with prices
  (`seed_ai_defaults.py:1122`). `openai-primary`, `nvidia-nim`, `deepseek`
  and `openrouter` (`openrouter/auto`, priority 40, `:1648`) have no
  prices, so `ModelProvider.is_priced` (`models.py:62`) is False, their
  calls record `estimated_cost` 0 (`_estimate_cost` `:1181`) and
  `budgets.find_refusal` never refuses them (`budgets.py:108`, `:110`). The
  chat adapter ignores OpenRouter's reported `usage.cost`
  (`openai_compat.py:102`–`:120`; only STT/TTS read it, `:235`, and
  `ai_core/tasks.py:31` corrects audio rows only). The HUD's `local_only`
  badge is "no row with cost > 0" (`hud/services.py:184`), so OpenRouter
  traffic shows as local. `seed_ai_defaults` uses `get_or_create`, so a
  price added to the seed reaches **new rows only**; the rows already on
  the owner's Mac keep 0.
- **Budgets.** `AIBudget` rows (`models.py:107`: purposes list,
  daily/monthly/session limits) seeded by `ai_core` migrations (latest
  `0019_intents_draft_prompt_and_budget`) and `seed_ai_defaults`. Checked
  **once**, at entry, before provider selection (`gateway.py:190`
  `_enforce_budget` `:714`): spend is the sum of `estimated_cost` over the
  covered purposes in the window (`budgets.py:77`). **Surprise — chat is
  not pre-estimated:** the estimate is computed for audio only (`:740`);
  a chat/embedding call is refused only once its window is already spent
  (docstring `:175`–`:178`), so each window can end over its limit by up
  to one call (and, with fallbacks, by every attempt of that call). The
  concurrency residual is documented (`budgets.py:16`–`:19`, "two
  concurrent calls can both pass"). Plain `chat` is covered by no budget
  today; only named purposes (audio, learning, skills, flows, …) are. A
  refusal is one row `error_type="budget_exceeded"`,
  `routing_reason="budget:<name>:<window>"`. There is no weekly window.
  `DATABASES` has one alias, `default` (`base.py:181`), whose test
  database name comes from `DJANGO_TEST_DATABASE_NAME` (`:184`–`:186`) so
  parallel worktree runs do not collide; `config/settings/test.py` is the
  test settings module; no `ATOMIC_REQUESTS`.
- **Personal data and fail-closed routing.** `complete(...,
  personal_data=True)` keeps only `personal_data_allowed` rows, primary
  **and** fallback, and fails closed with `NoProviderAvailable` +
  `routing_reason="personal_data_required"` (`gateway.py:168`–`:173`,
  `:710`, `:1072`). STT/TTS are always personal (`:394`, `:449`, `:531`).
  Callers decide the flag (34 production modules pass `personal_data=`;
  conversations carry the one-way `personal_data` flag,
  `assistant/models.py:71`, `:80`). **Gap:** nothing forbids a *fallback*
  from a local row to a cloud row the owner once allowed for personal data
  (e.g. the TTS `tr` route to `voice-tts-local` falling back to an enabled
  `openrouter-tts`): the filter is per row, not per chain, and there is no
  "local-only" class at all.
- **Compression** (`ai_core/compression.py`) runs after budget and
  selection, before any adapter call, sized for `providers[0].model_id`
  (`gateway.py:224`); its report is copied into the call's
  `context_report["compression"]`; every tiered or untiered purpose must be
  classified `COMPRESSION_BYPASS` (`:48`) / `ELIGIBLE` / `NOT_APPLICABLE`
  (`ai_core/tests/test_compression.py:261`). Off by default.
- **Voice / TTS.** `synthesize` (`gateway.py:422`) picks the provider by
  `settings.VOICE_TTS_ROUTES[language]` (`base.py:805`: `tr` →
  `voice-tts-local` voice `tr_TR-dfki-medium`, `en` → `voice-tts-local-en`
  voice `en_US-lessac-medium`) as a `preferred` row that can never widen
  the eligible set; params merge in `_tts_params` (`:482`;
  `VOICE_TTS_PROVIDER_PARAMS` `base.py:818` gives `openrouter-tts` voice
  `alloy`). **speaches picks the Piper voice from the model id and ignores
  the request's `voice`** (`seed_ai_defaults.py:1356`,
  `docs/runbooks/voice-setup.md:58`), so every local voice is its own
  provider row (`voice-tts-local`, `voice-tts-local-en`, seeded only with
  `VOICE_API_KEY`). `openrouter-stt`/`openrouter-tts` are seeded
  **disabled** and not personal-allowed (`:1383`–`:1419`). There is no
  voice catalogue, no owner voice choice (routes are env only), no preview.
  One caller per path: `voice/services.py:169` `synthesize_sentence` (web
  and live voice), `voice/eval/replay.py:150`, `ops/preflight.py:726`.
  `voice` may import only core, workspaces, ai_core, assistant
  (`pyproject.toml:707`); `audit` is absent from that contract's forbidden
  list, but its comment (`:702`–`:704`) records that voice writes no audit
  row today and that adding one "needs a named event". Nothing imports
  `voice` (`:727`).
- **Approval gate for tools.** Gated tools are `tools.registry.ToolSpec`
  (`tools/registry.py:57`) registered by the owning app at `ready()`;
  the closest pattern is `sandbox/code_run.py` (`code_run`, Phase 17 D8):
  snapshot built in `precheck_request` + `prepare_payload` (`:257`, `:265`),
  re-checked in `create_execution` (`:366`), run once by a worker,
  results only on the card (`describe_execution` `:317`),
  `request_origins={"human","flow"}`, `request_channels={"web","system"}`
  (`:603`–`:604`), `authorize_decision` = personal workspace owner (`:341`),
  never inside an unattended run. Binary output precedent:
  `connectors.BrowserCapture` (`connectors/models.py:560`, PNG in a
  Postgres `BinaryField`, owner-only view, never shown to a model, pruned
  after 7 days). There is no `MEDIA_ROOT`/`FileField` storage anywhere and
  Pillow is not a dependency. Trash: ADR-009 `deleted_at` + live managers,
  `TRASH_RETENTION_DAYS` 30 (`base.py:485`); permanent purge is the gated
  `purge_trash` (`tools/purge.py`, keys `:114`–`:124`; it imports each
  owning app's purge service, e.g. `intents.services` `:42`).
- **Preflight.** `check_providers` (`ops/preflight.py:493`) makes one
  pinned call per row (`only_provider`) and WARNs on disabled/keyless rows;
  `check_voice_config` (`:869`) holds `voice_providers`, `voice_routes`
  (`:780`), `voice_budget` (`:819`), `voice_eval_budget`; purpose rows
  (`skills_ai`, `intents_ai`, …) check tier + budget + prompt (`:2845`).
  There is no row for pricing, chains, pools, budget overrun or images.
  `CHECKS` registry `:5243`.
- **Import contracts.** 69 contracts. `ai_core` imports no business app
  (`pyproject.toml:200`; one exemption: the audited
  `set_provider_personal_data` command → `audit.services`). Every new
  kernel app must join the kernel-wide lists (core, config, ai_core,
  audit, "no app may import ops").

## Decisions

### D1 — Where each piece lives (one-way imports)
| Piece | Lives in | Reached by |
|---|---|---|
| Attempt accounting, reservations, chains, hints, cooldowns, key pools, locality | `ai_core` (`gateway`, new `ai_core.routing`, `ai_core.pools`) | every gateway caller (unchanged signatures) |
| Image capability + adapter + `generate_image` | `ai_core` (`adapters`, `gateway`) | `media` |
| Generated images, the `image_generate` gated tool | new kernel app `media` | `tools.purge` (purge key only), `ops`, `config/urls.py` |
| Voice catalogue + owner voice choice + preview | `voice` (`VoicePreference`) | — (leaf) |
| Locality / pool admin commands | `ai_core.management.commands` (audited, the `set_provider_personal_data` exemption pattern) | operator |

`media` may import core, workspaces, audit, ai_core, tools (registry only)
— never assistant, approvals (string FK only), connectors, flows,
proactive, memory, skills, channels or voice. Nothing imports `media`
except `tools.purge` (the `image_ids` key, like `intents`), `ops` and the
URL root. `media` joins every kernel-wide contract (core, config, ai_core,
audit, "no app may import ops", the "only X may import proactive/flows"
lists). `ai_core` stays free of business imports: routing state lives in
the Django cache and `ModelUsage`, never in another app; the two new
audited commands get the same narrow `→ audit.services` exemption as the
existing one. Each branch adds its contracts; the reviewer runs
`uv run ruff check . && uv run lint-imports`.

### D2 — Every attempt is its own `ModelUsage` row
- New fields on `ModelUsage` (migration, no data rewrite): `call_id`
  (UUID, null for old rows, indexed), `attempt` (small int, default 1),
  `is_final` (bool, default True — every existing row is a final row; a
  migration test asserts the defaults on a pre-existing row).
- One row per **adapter request**: each retry, each pool key, each chain
  entry. Failed attempts carry their `error_type`, the provider, the
  routing reason, `context_report["key_slot"]` (slot index, never the env
  var value) and their own cost (0 unless the provider reported one or a
  stream had already produced text, `fallback_output_chars` as today).
  The **final** row (`is_final=True`) is the served attempt or, on total
  failure, the last attempt; it alone is returned
  (`GatewayResult.usage`), passed to `on_usage` (still exactly once) and
  linked from `Message.model_usage`. It keeps `context_report["attempts"]`
  as a summary list for existing readers. A budget refusal and a
  no-provider failure stay one final row each. `record_external_usage` is
  unchanged (one final row).
- **`generation_id` and cost correction.** Each attempt row stores the
  `generation_id` its own response carried; `correct_usage_cost` is
  scheduled per row id for every row with `cost_source="configured_price"`
  and a `generation_id` (normally only the served, final row).
- **Compression** is computed once per call; its block is written on the
  **final row only**, so per-attempt rows never multiply it.
- **Readers (each with its own test):**
  | Reader | Rows | Notes |
  |---|---|---|
  | `ai_core.budgets.spent` | all | attempt cost is real spend; `in_flight` estimates count (D4) |
  | `hud.cost_section` | calls / failed: `is_final`; tokens, cost: all | `local_only` from locality (below) |
  | `hud._provider_status` | all attempt rows | `_NOT_PROVIDER_FAILURES` gains `in_flight`, `lost` (a lost worker says nothing about the provider), `reservation_unavailable` and `invalid_output`; `budget_exceeded` stays; a failing primary is visible even when the fallback served |
  | `hud` usage rows (`:340`) | per the same split | |
  | `voice.usage_receipt` | calls, failed calls, per-purpose counts: `is_final`; tokens, cost: all; `audio_seconds`: `is_final` only | an audio fallback must not double the seconds |
  | `memory.evals.runner.db_month_spend`, `run_spend` | all | cost |
  | `memory.evals.runner.compression_totals` | `is_final` | applied calls counted once |
  | `ai_core.tasks.apply_cost_correction` | the row id it was given | unchanged per-row contract |
  | `ops/preflight.py` usage readers | stated per row in the PR | |
  The branch greps every `ModelUsage` reader again and lists any it adds.
- The gateway docstring (`gateway.py:3`) and ADR-003's wording are brought
  in line: ADR-023 records that the 2026-11-20 amendment is now
  implemented, and that "one gateway call" is `call_id`.

### D3 — Locality, metered rows and pricing honesty
- **Locality (lands in branch 1a with the attempt rows).**
  `ModelProvider.locality` ∈ `local | cloud`. Backfill (migration, from
  data, not names): `fake` rows → `local`; a row whose `base_url` host is
  loopback (`127.0.0.0/8`, `::1`, `localhost`) or `host.docker.internal`
  → `local`; everything else, including an empty `base_url` on an
  OpenAI-compatible row (it means the vendor's cloud endpoint) → `cloud`.
  `.local` (mDNS) names are **not** local: any LAN host can answer them.
  A backfill test covers each seeded row. Read-only in the admin; changed
  only by `manage.py set_provider_locality <name> --local|--cloud`
  (audited `ai_core.provider_locality_changed`; `--local` refused unless
  the host passes the loopback rule). Because `base_url` stays
  admin-editable, the rule is **re-checked at selection time**: a row
  marked `local` whose current host fails it is treated as `cloud` for
  that call, and preflight `routing_chains` FAILs on it. One function,
  `ai_core.routing.effective_locality(provider)`, implements the rule and
  is used everywhere: normal selection, `only_provider` pins (preflight
  included), the backfill, `set_provider_locality` and the preflight rows
  — no second copy of the loopback check.
- `hud.cost_section.local_only` becomes "no final row today served by a
  row that is (effectively) cloud" — locality, not cost.
- **Metered.** A row is *metered* when `locality == cloud` **or**
  `is_priced`. Every metered row needs a **ceiling** for worst-case
  estimates: new nullable fields `ceiling_input_price_per_mtok`,
  `ceiling_output_price_per_mtok` (chat/embedding) and
  `ceiling_price_per_image` (D7); audio uses its configured prices as
  today. The estimate price is `max(configured price, ceiling)`. This
  matters for rows that report their cost but are configured at 0
  (`openrouter/auto` routes to arbitrary models): without a ceiling their
  worst case is unknown.
- **No ceiling, no budgeted call.** A metered row with neither a non-zero
  price nor a ceiling is **ineligible for every purpose covered by an
  active `AIBudget`** (skipped, `skipped:no_ceiling` in the attempts
  summary) and preflight `provider_pricing` FAILs naming the row and the
  budgeted purposes it would serve. Unbudgeted purposes (plain `chat`
  today) are unaffected, so nothing breaks silently; the owner either adds
  a ceiling or a budget.
- **Upgrade path for existing rows (owner step before deploying 1b).**
  The rows already on the Mac (`openai-primary`, `nvidia-nim`, `deepseek`,
  `openrouter`, any owner-added cloud row) are unpriced with no ceiling,
  so on the day 1b merges they would silently stop serving budgeted
  purposes and those calls would reroute (to local rows, or fail closed).
  Branch 1b therefore ships:
  - `manage.py seed_ai_defaults --fill-ceilings [--dry-run]`: opt-in, for
    each active cloud row with no price and no ceiling, prints the
    budgeted purposes it currently serves (from the budgets, tiers and
    eligibility) and, without `--dry-run`, writes the seed's documented
    placeholder ceiling (and `max_output_tokens` for OpenAI-compatible
    rows) — never touching a row that already has a price or ceiling;
    audited `ai_core.provider_ceilings_filled` (row names, values).
  - preflight `provider_pricing` lists the same row → budgeted-purposes
    table with "run `seed_ai_defaults --fill-ceilings` or accept the
    reroute" until the owner acts.
  - The runbook's **"before deploying 1b"** step: run `--fill-ceilings
    --dry-run`, then either run it (and verify the values) or record that
    the listed purposes may reroute. The 1b PR description repeats the
    step; merging 1b to the owner's running install waits for it.
- **Reported cost.** The chat adapter parses OpenRouter's reported cost
  and generation id when present (`AdapterResult.reported_cost` /
  `generation_id`, the audio fields' pattern) from a hand-written fixture
  of the documented response shape (fixture header: doc URL + date read);
  absent or malformed → configured price, row marked
  `cost_source="configured_price"`; `correct_usage_cost` also corrects
  chat rows. Every row whose cost changes after it was first written —
  chat, embedding, audio, image; by a reported cost above the reservation
  or by a lookup correction — keeps `context_report["estimated_cost_
  before_correction"]` (today written for audio corrections only,
  `ai_core/tasks.py:51`) next to `reserved_estimate_usd` (D4). The owner confirms the live shape with `manage.py preflight
  --cost-probe` (one tiny pinned call to the `openrouter` row, prints only
  whether a cost field came back) and records it in the runbook.
- **Seeded placeholder prices** are added for the seeded cloud chat rows
  (`get_or_create` defaults: **new rows only**). The rows already on the
  Mac keep 0 until the owner sets a price or ceiling — the runbook lists
  this as an owner step before the go/no-go month starts. Admin help text
  on every price/ceiling field: "verify against the provider's current
  price list".

### D4 — Budgets hold across fallbacks (no window over its limit)
- **Per-attempt check.** The entry check stays (a spent window refuses
  before any selection, as today), and every **metered** attempt is
  checked again against that attempt's own candidate, its own estimate and
  the spend (including reservations) of the attempts before it.
- **Worst-case estimate without changing requests.** Input tokens ≈
  characters / 4 over the messages; output tokens = the adapter's
  **effective** cap, exposed as `adapter.effective_max_output_tokens(params)`:
  Anthropic → `params["max_tokens"]` or its own default 1024 (unchanged
  behaviour); OpenAI-compatible → `params["max_tokens"]`, else the row's
  new nullable `ModelProvider.max_output_tokens`, else **unknown**. The
  gateway never mutates `params`. Deliberate, tested change: when
  `max_output_tokens` is set on a row, the OpenAI-compatible adapter sends
  it as `max_tokens` if the caller sent none (null = today's request
  exactly, pinned by a test). A metered row whose effective cap is unknown
  is treated like a row with no ceiling (ineligible for budgeted purposes,
  `provider_pricing` FAIL). Images: ceiling per image × n (D7). Audio:
  unchanged (`_audio_unit_cost`).
- **Reservation connection.** `settings.AI_RESERVATION_DB_ALIAS`
  (default `ai_reservations`) names a second alias that is a copy of
  `default`'s settings (same database, user and host; its own
  connection), built in `base.py` from `DATABASES["default"]` with
  `TEST = {"MIRROR": "default"}` — so the test runner creates **no second
  test database** (the `DJANGO_TEST_DATABASE_NAME` name stays the only
  one; parallel worktree runs cannot collide) — and
  `AUTOCOMMIT = True`, `CONN_MAX_AGE` as `default`. Migrations run on
  `default` only (a router returns `allow_migrate=False` for the alias).
  `config/settings/test.py` sets `AI_RESERVATION_DB_ALIAS = "default"`,
  so ordinary tests keep today's single-connection behaviour (fixture rows
  inside the test transaction stay visible, no Django `databases`
  restriction trips); only the dedicated tests below switch it back to the
  real alias with `pytest.mark.django_db(transaction=True,
  databases=["default", "ai_reservations"])`. With the override, the
  reservation steps run on the test's own connection inside its
  transaction: ordinary tests exercise the accounting, **not** the
  production isolation (independent commit, lock release before the
  call, rollback survival). That is stated in `test.py` next to the
  override, asserted by one test (the override is active in ordinary
  tests and inactive in the dedicated ones), and covered only by the
  dedicated `transaction=True` tests.
- **Before 1b merges** the branch records a spike result in its PR, on
  the installed Django (5.2.x, `backend/uv.lock`): MIRROR behaviour
  verified (the alias resolves to the same test database under
  `DJANGO_TEST_DATABASE_NAME`; no second test database created; the
  dedicated tests see each other's committed rows across the two
  connections); `transaction=True` flush/cleanup leaves no rows behind
  for the next test; teardown's `DROP DATABASE` succeeds while the alias
  had been opened — a session-scoped finalizer closes every alias's
  connections (`connections.close_all()`) before teardown; and the same
  with `--reuse-db` (if pytest-django's reuse is used) and with two
  parallel worktree runs under different `DJANGO_TEST_DATABASE_NAME`s.
- **Every write to an attempt row of a metered attempt goes through the
  reservation connection, in autocommit** — the reserve insert, the
  final update after the call, and the `finally` close — never through
  `default`. So a caller's open atomic block on `default` can neither hide
  an attempt's real cost from the next attempt's budget check (the
  fallback is judged on committed spend) nor, by rolling back, leave a row
  stuck `in_flight`; the attempt row commits independently of the
  caller's transaction, which is correct: the money was spent either way.
  (`Message.model_usage` and other caller-side FKs to the final row are
  written by the caller on `default` after the row is committed, so they
  see it.)
- **The reserve step.** A short `transaction.atomic(using=alias)` with
  `SET LOCAL lock_timeout = '2s'` (so it can never wait forever behind a
  caller that holds `FOR UPDATE` on spend-relevant rows): a
  transaction-scoped Postgres advisory lock per covering budget (sorted by
  name, no deadlock), re-read spend on the alias, insert the attempt row
  with `estimated_cost = estimate`, `success=False`,
  `error_type="in_flight"`, commit — the lock is released at that commit,
  **never held across the provider call**. A lock timeout is a
  `budget_unavailable` skip of that candidate. After the call the same
  row is updated on the alias (real tokens/cost/outcome, `is_final` as
  appropriate); the reservation-time estimate stays in
  `context_report["reserved_estimate_usd"]` (D10 grading). Streaming: the
  reserved row is closed on the alias in a `finally` — success, error, and
  `GeneratorExit` (client disconnect, `error_type="client_disconnect"` as
  today) alike.
- **Reservation connection down → fail closed.** If the alias cannot
  connect or the reserve transaction errors, the metered attempt is **not
  sent** (no provider call); the gateway skips it (`skipped:reservation`)
  and continues with unmetered candidates; with none left it writes one
  final row on `default` (`error_type="reservation_unavailable"`, cost 0)
  and raises a `GatewayError`. Unmetered (local, fake) attempts take no
  lock and are written on `default` after the call, as today — the local
  hot path does not change.
- **Connections.** Each web/worker thread that makes a metered call holds
  up to two Postgres connections; the runbook notes the
  `max_connections` budget (workers × threads × 2 + headroom).
  `close_old_connections` (Django's request signals, Celery's task
  hooks) iterates all aliases, so the reservation alias is recycled like
  `default`; a test asserts the alias is closed at request end.
- **Stale reservations.** A row left `in_flight` by a lost worker keeps
  its estimate (conservative) and is closed to `error_type="lost"` by a
  beat (`ai_core.tasks.close_stale_attempts`, every 5 min, rows older
  than **20 min**, on the alias); preflight flags any `in_flight` row
  older than **60 min** (the beat is behind).
- **Refusal inside a chain.** A metered candidate that would break a cap
  is skipped (`skipped:budget:<name>` in the attempts summary; no row —
  nothing was attempted) and selection continues. In branch 1b, with no
  chains yet, the candidate list is still today's `eligible[:2]`: a
  refused primary falls to the fallback when that fallback is unmetered
  or fits; otherwise the final row is `budget_exceeded`. From branch 2 on,
  the same rule walks the whole chain, so an exhausted cloud budget can
  fall through to an unmetered local entry.
- Residual stated in ADR-023: a provider-reported or lookup-corrected cost
  above the ceiling-based estimate can still exceed a window; D10 grades
  that case separately, and the reservation keeps it to that one call.

### D5 — The never-to-cloud rule
- **L1 (unchanged):** `personal_data=True` → only `personal_data_allowed`
  rows, fail closed.
- **L2 (new) — a local primary never falls back to cloud.** For a
  personal-data call, once the selected primary is an (effectively)
  `local` row, every later candidate — fallback, chain entry, tier,
  priority, hint, route, pool — must be `local` too; cloud candidates
  after a local primary are dropped. A personal-allowed cloud row that is
  itself the primary (lower priority number, the first chain entry, or a
  language route) serves exactly as today; L2 says nothing about what
  follows a cloud primary beyond L1.
- **Declared behaviour change.** L2 changes today's selection in one case
  only: a personal call whose priority/route order is local → cloud (e.g.
  the `tr` route `voice-tts-local` with an enabled, personal-allowed
  `openrouter-tts` behind it) loses that cloud fallback. ADR-023 and the
  runbook state it. Every other call — non-personal, or personal with a
  cloud primary — selects **byte for byte** as before when no chain or
  hint is configured; pinned regression tests cover (a) a non-personal
  call, (b) a personal call with a personal-allowed cloud primary and no
  chain (unchanged), (c) the local → cloud case (cloud dropped).
- **L3 (new) — local-only calls.** `complete/embed/generate_image(...,
  local_only=True)` and `settings.AI_LOCAL_ONLY_PURPOSES` (default empty;
  the owner may list purposes) admit `local` rows only, primary included,
  fail closed (`routing_reason="local_only_required"`). A card marked
  "yalnızca yerel" (D7) executes with `local_only=True`.
- Locality and flags are evaluated on the rows fetched for **this** call
  (no cache). `only_provider` pins still obey L1/L3.

### D6 — Chains, hints, cooldowns and key pools
- **Chains.** `settings.AI_ROUTING_CHAINS` (`purpose → [provider name,
  …]`, at most `AI_ROUTING_MAX_CHAIN` = 4 entries; parsed from
  `AI_ROUTING_CHAINS_JSON`, default `{}`), validated at startup and by
  preflight (every name an existing row of the purpose's capability, no
  duplicates). With a chain the order is the chain's, filtered by
  eligibility (L1–L3, active, keyed, ceiling for budgeted purposes, not
  cooling down); `routing_reason="chain:<i>"`. A purpose without a chain
  or hint keeps today's selection (D5's declared L2 case aside).
- **Hints.** `settings.AI_ROUTING_HINTS` (`purpose → cost | latency |
  quality`, default `{}`) orders candidates of a purpose **without** a
  chain, inside today's tier-first ordering: `cost` = cheapest worst-case
  estimate first (unmetered first); `latency` = lowest p50 `latency_ms` of
  successful attempt rows of that provider over 24 h (≥ 5 samples, else
  priority); `quality` = strong > mid > cheap tier membership, then
  priority. `routing_reason="hint:<kind>"` / `fallback:<n>`. A hint never
  adds a provider that eligibility removed.
- **Cooldown (circuit breaker).** After `AI_PROVIDER_FAILURE_THRESHOLD`
  (3) consecutive retryable failures a provider is skipped for
  `AI_PROVIDER_COOLDOWN_SECONDS` (60) — a cache key per provider id, no
  DB writes; skipped entries appear in the final row's attempts summary
  (`skipped:cooldown`). Pinned preflight calls ignore cooldowns. With
  `LocMemCache` (no Redis) cooldowns are per process — documented, and
  preflight `routing_chains` / `provider_pools` WARN when the cache
  backend is LocMem.
- **Key pools.** `ModelProvider.api_key_env_vars` (JSON list of env var
  **names**, ≤ 8; slot 0 is the existing `api_key_env_var`). Names must
  match `^[A-Z][A-Z0-9_]{0,90}_(API_KEY|KEY)(_[0-9]{1,2})?$` and must not
  start with a denied prefix (`DJANGO_`, `DATABASE_`, `POSTGRES_`,
  `REDIS_`, `CELERY_`, `SECRET_`, `FRIDAY_CREDENTIAL_KEY`, `AWS_`,
  `GITHUB_`, `SSH_`, `AGE_`) — so the gateway can never be pointed at an
  unrelated secret and send it to a provider. Values only in env — never
  the database, the vault, a log, an audit row or a `ModelUsage` row
  (only the slot index). A row is eligible when any slot's env var is set.
  Changed only by the audited `manage.py set_provider_key_pool <name> VAR …`
  (admin read-only). Sticky selection: the first slot not cooling down.
  On `rate_limit` the attempt row is written, that slot cools down for the
  provider's `Retry-After` (parsed by the adapter, capped at 300 s;
  default 60 s) and the **next slot is tried at once, without the backoff
  sleep**; when every slot is cooling, selection moves to the next
  provider. An `auth_error` on a slot cools that slot for 1 h and
  continues (one revoked key does not kill the pool) and is surfaced by
  preflight. Other retryable errors keep today's retry/backoff on the same
  slot. Pools are for the owner's **own** keys within each provider's
  terms; the runbook says so, and the default pool size is 1.
- `get_adapter(provider, key_slot=…)` passes the slot; `BaseAdapter.
  _api_key` reads that slot's env var. Streaming: chain/pool/fallback apply
  only until the first chunk (unchanged rule).
- Compression stays sized for the first candidate; a chain whose later
  entries have smaller context windows is a preflight WARN, not a runtime
  check.

### D7 — `image.generate` (gated, budgeted, stored under ADR-009)
- **Gateway.** `ModelProvider.Capability.IMAGE`, `price_per_image` and
  `ceiling_price_per_image` (Decimal; part of `is_priced`/metered);
  `BaseAdapter.generate_image(prompt, *, params, purpose) →
  ImageAdapterResult(images: list[bytes], content_type, reported_cost,
  generation_id)`; `InferenceGateway.generate_image(purpose, prompt, *,
  params, actor, workspace, personal_data, local_only, budget_session,
  only_provider, on_usage)` with D2–D6 semantics. The fake adapter returns
  a tiny deterministic PNG. `image.generate` joins `AI_UNTIERED_PURPOSES`
  (capability selects), `COMPRESSION_NOT_APPLICABLE`, and
  `test_purpose_coverage.GATEWAY_CALLS` gains `generate_image`.
- **Providers.** `image-local`: an OpenAI-compatible
  `/v1/images/generations` endpoint on loopback, seeded only when
  `IMAGE_LOCAL_API_KEY` (non-secret placeholder, the `VOICE_API_KEY`
  pattern) is set, `locality=local`, `personal_data_allowed=True`, cost 0.
  **Choosing and installing the server is an owner step**: the branch
  lists candidate servers that expose that endpoint on Apple silicon with
  their licences and model licences in the runbook, and installs, downloads
  and runs nothing itself; the adapter is tested against `httpx.MockTransport`
  with a fixture of the documented OpenAI images response shape (doc URL +
  date in the fixture). `openrouter-image`: seeded **disabled**, `cloud`,
  not personal-allowed, with a placeholder `ceiling_price_per_image`; the
  owner enables it in the admin. Its request/response shape is a
  hand-written fixture from OpenRouter's documentation (URL + date), parsed
  tolerantly; the owner confirms it live with `preflight --image-calls`
  and the runbook records the result.
- **Output checks (stdlib only, no new dependency).** Each image ≤
  `IMAGE_MAX_BYTES` (8 MB); type by signature, PNG/JPEG/WebP only (never
  SVG, GIF or anything with script). Truncation rules: PNG = signature,
  `IHDR` as first chunk, chunk lengths walk to an `IEND` chunk that ends
  exactly at the last byte; JPEG = `FFD8` start, a `SOFn` segment before
  the scan, `FFD9` as the last two bytes; WebP = `RIFF` size field equal to
  `len − 8`, `WEBP` form type, a `VP8 `/`VP8L`/`VP8X` chunk with readable
  dimensions. Dimensions: accepted when each side is within 256–2048
  (providers round sizes); the **actual** width/height are recorded, the
  requested size is the closed set `IMAGE_SIZES` (`512x512`, `1024x1024`,
  `1024x1536`, `1536x1024`). Anything else is `invalid_output` and the
  bytes are dropped. `n = 1` in v1.
- **The tool.** `media.image_generate`, a `ToolSpec` registered by
  `MediaConfig.ready()` (the `code_run` pattern): card arguments `prompt`
  (≤ 1000 chars; control and invisible format characters refused, the
  `code_run` rule), `size` (closed set), `provider_class` ∈ `local` (default)
  | `any` (offered only when an active cloud image row exists and the
  source conversation is not `personal_data`/private). The card shows the
  exact prompt, size, provider class, the ceiling-based estimated cost of
  the dearest eligible candidate and the month's `image` budget left.
  Proposed by a web chat turn or a person on the web (`origin=human`) or an
  approved flow's `approval` step (`origin=flow`, literals only); channels,
  voice, agents, delegates, the harness and MCP are refused
  (`request_origins`, `request_channels`). Decided on `/approvals` over the
  web by the personal workspace's owner only (`authorize_decision`).
  Personal workspace only in v1. Never runs inside an unattended run.
- **Execution.** `media.tasks.run_image_job` claims the `pending`
  `ImageJob` once (no replay: a lost worker → `unknown_outcome`), calls
  `generate_image` with `personal_data` = the source conversation's flag
  and `local_only = (provider_class == "local")`, validates the output and
  stores it. Results reach the owner on the card (`describe_execution`)
  and `/media` only — never a model (no vision path), never a channel.
- **Storage.** `media.GeneratedImage` (workspace-scoped; `job` FK,
  `image` `BinaryField`, `content_type`, `width`, `height`, `size`,
  `sha256`, `provider` name, `cost`, `kept`, `deleted_at`; live/all
  managers). Postgres is the source of truth (ADR-005); no files on disk.
  Every list/queryset that does not serve the bytes uses `.defer("image")`
  (tested with a query-capture assertion). Served by `GET
  /api/v1/media/images/<id>` (owner, web, own workspace) with `Content-Type`
  from the signature, `X-Content-Type-Options: nosniff`,
  `Content-Security-Policy: default-src 'none'; sandbox`,
  `Content-Disposition: inline`, `Cache-Control: private, no-store`,
  through the BFF.
- **ADR-009 semantics.** Owner trash/restore over the web (reversible,
  `deleted_at`); permanent early purge only through `purge_trash` with a
  new `image_ids` key (gate-class); trashed images are purged by the
  retention beat after `TRASH_RETENTION_DAYS`. **Retention:** an image not
  marked `kept` moves to trash after `IMAGE_RETENTION_DAYS` (90) — a trash
  move, not a delete — so it stays restorable for another 30 days.
  **Storage cap:** `IMAGE_STORAGE_MAX_MB` (512, per workspace, trashed
  included until purged); a new card is refused `media.storage_full`;
  Friday never deletes to make room. Count cap `IMAGE_MAX_PER_DAY` (20,
  local images cost 0 so the budget cannot cap them).
- **Budget.** `AIBudget` `image` over `image.generate`:
  `AI_BUDGET_IMAGE_MONTHLY_USD` 3, `AI_BUDGET_IMAGE_DAILY_USD` 0.5 (ai_core
  migration `0020`, the `0012` pattern: created once, owner edits win; a
  test keeps it equal to `seed_ai_defaults`). A refusal ends the job
  `budget_exceeded` with nothing stored.
- **Audit.** `media.image_requested/generated/failed/trashed/restored/
  purged/expired` with job id, size, sha256, provider name, cost and closed
  outcome codes — never the prompt text or image bytes (the prompt lives
  on the approval payload the owner already sees).
- UI: `frontend/src/app/(shell)/media/page.tsx` (grid, keep, trash,
  restore, open); the approval card renders the image when succeeded.

### D8 — Extra TTS voices
- **Catalogue rows.** `VOICE_TTS_EXTRA_VOICES` (comma list of
  `<lang>:<model id>`, default empty) makes `seed_ai_defaults` create one
  row per voice (`voice-tts-<slug>`, TTS, `local`, personal-allowed, cost
  0, priority ≥ 7, on the `VOICE_BASE_URL` server) — because speaches
  selects the voice by model id, a voice is a row. Pulling a voice into
  speaches is an owner step; the runbook shows how and records each
  voice's model-card licence (the agent downloads nothing). Cloud voices:
  `OPENROUTER_TTS_VOICES` (closed list of voice ids for `openrouter-tts`,
  default the current `alloy` only), usable only while that row is active
  and personal-allowed (the existing d2 step).
- **Owner choice.** `voice.VoicePreference` (personal workspace; language →
  provider row name + optional voice id). `GET /api/v1/voice/voices`
  (owner, web: eligible TTS rows per language with label, locality, price),
  `PUT /api/v1/voice/preferences` (owner, **web only** — a spoken utterance
  or a channel never changes it, ADR-015), `POST /api/v1/voice/voices/
  preview` (a fixed sentence per language, `voice.tts` purpose and budget,
  throttled). `synthesize_sentence` passes the preference as the
  `preferred` row; the gateway still admits it only if eligible (a
  preference can never widen the set) and L2 applies: a local preferred
  voice never falls back to cloud. Unset preference = today's routes.
- **Audit.** A preference change writes one named audit event,
  `voice.preference_changed` (language, row name; no audio, no text) —
  the "named event" the voice contract's comment asks for
  (`pyproject.toml:700`–`:705`); the branch updates that comment and adds
  no other audit write to `voice` (utterances stay unaudited). `audit` is
  not on the contract's forbidden list, so no `ignore_imports` exemption
  is needed; the reviewer confirms with `lint-imports`.
- UI: the voice section of the settings page (language → voice select,
  preview button). Live voice (nodes) uses the same preference.

### D9 — ADR-023 (Proposed), settings, prompts
- **ADR-023 "Provider routing v2 and generated media"** (Proposed, branch
  1a; later branches amend it as they land): per-attempt accounting with
  `call_id`/`is_final` (implements the ADR-003 2026-11-20 amendment and
  corrects the gateway's one-row wording); locality with the loopback rule
  and selection-time re-check; metered rows, ceilings and effective output
  caps; reservations committed before the network on their own alias;
  L1–L3 with the declared L2 behaviour change; chains/hints/cooldowns;
  env-only key pools with the name rule (why not the vault); `image.generate`
  as a gated tool with ADR-009 storage and retention; voice preferences as
  web-only, audited owner settings; the implementation policy (fixtures
  from documentation, live probes are owner steps). Builds on ADR-003,
  ADR-004, ADR-005, ADR-009, ADR-010 decision 5, ADR-015.
- New settings in `.env.example` with safe defaults (all named above; no
  values for keys). No new prompt templates (image prompts are owner text,
  sent as is). Every new purpose classified for compression and the
  purpose-coverage test.

### D10 — Preflight
- `provider_pricing` (D3/D4): FAIL on an active, keyed, metered row with
  no non-zero price and no ceiling, or with an unknown effective output
  cap, when an active budget covers a purpose it can serve; WARN for the
  same row when only unbudgeted purposes reach it. Lists rows still at
  seeded-placeholder prices as WARN "verify". Until the owner acts, it
  prints the D3 upgrade table (existing row → budgeted purposes it serves
  → "run `seed_ai_defaults --fill-ceilings` or accept the reroute").
- `routing_chains` (D5/D6): chains and hints valid; a `local` row whose
  host fails the loopback rule FAILs; context-window mismatch WARN; cache
  backend LocMem WARN; cooling providers listed.
- `provider_pools` (D6): per pool slot, env var set (name rule re-checked)
  or WARN; one pinned call per slot only with `--pool-calls` (an owner
  step: it spends money).
- `ai_budgets`: every purpose a metered eligible row could serve is
  covered by an active `AIBudget`, else WARN with the list.
- `ai_budget_overrun` (the go/no-go), counted from
  `AI_BUDGET_OVERRUN_SINCE` (the branch-1b merge date, set in the
  closeout): for the current and the previous calendar month, every
  daily/monthly window of every budget is graded —
  **FAIL "reservation"** when spend counted from reservation-time
  estimates (`reserved_estimate_usd` for metered rows, the written cost
  for unmetered rows) already exceeds the limit (the reservation logic
  failed); **WARN "correction"** when the window exceeds its limit only
  because reported or lookup-corrected costs (`estimated_cost_before_
  correction` present) exceeded their estimates (amount shown); PASS
  otherwise. `lost` rows count at their reserved estimate in both sums
  and are never graded as a correction. Also FAIL on any `in_flight`
  row older than 60 min. The owner records each month's result (date,
  the row's output line) in the go/no-go table of
  `docs/runbooks/providers-media.md`.
- `image` (D7): rows, `image` budget, the retention/purge beats scheduled,
  storage used vs cap; `provider:image-local` pinned round trip (local
  only); a cloud image row is called only with `--image-calls` (owner).
- `voice_catalogue` (D8): every catalogue row and preference names an
  eligible row; extends `voice_routes`.
- `check_providers` covers the `image` capability and pool slot 0;
  `--cost-probe` (D3) is a separate, owner-run flag. Local/fake pinned
  calls run by default as today; every cloud call and probe obeys the
  owner-opt-in rule of the implementation policy (`make preflight-owner`:
  `FRIDAY_OWNER_PROBE=1` + interactive `yes`), else `WARN … owner step`,
  which is never a go/no-go failure.

## Branches (in order; each reviewed by an independent Sonnet reviewer,
APPROVE before merge into `integ/phase-13`)
1a. `feat/p19-attempt-rows` — D2 + D3 (locality part) + ADR-023
   (Proposed): `call_id`/`attempt`/`is_final` with the migration-default
   test, one row per adapter request, `generation_id` per attempt row,
   compression on the final row, every reader in the D2 table with its own
   test, `ModelProvider.locality` + data backfill + `set_provider_locality`
   + selection-time host re-check (`effective_locality`), HUD
   `local_only` from locality; the no-live-calls enforcement (preflight
   cloud calls owner-opt-in in `Command.handle` only, `make
   preflight-owner`, the runbook notes listed in the policy, the autouse
   `connect` guard with its marker exemptions, `PROVIDER_KEY_ENV_VARS`
   unset in tests). No budget or routing behaviour changes. Lands
   first.
1b. `feat/p19-budget-reservations` — D3 (metered, ceilings, reported chat
   cost from documented-shape fixtures, chat cost correction, seeded
   placeholder prices + admin help text, `seed_ai_defaults
   --fill-ceilings`, `--cost-probe` owner flag) + D4 (effective output
   caps, `max_output_tokens`, per-attempt checks, `AI_RESERVATION_DB_ALIAS`
   with the MIRROR test wiring and the test-settings override, every
   attempt-row write on the alias in autocommit, the close-all session
   finalizer, `lock_timeout`, fail
   closed when the alias is down, streaming `finally`,
   `close_stale_attempts` beat, refusal-then-fallback within
   `eligible[:2]`) + preflight `provider_pricing`, `ai_budgets`,
   `ai_budget_overrun`. Merge prerequisites: the test-DB spike result in
   the PR; deploying to the owner's install waits for the owner's
   "before deploying 1b" step (D3 upgrade path).
2. `feat/p19-routing-chains` — D5 (L2 with the declared change and its
   three pinned tests, L3, `local_only`, `AI_LOCAL_ONLY_PURPOSES`) + D6
   (chains, hints, cooldowns) + preflight `routing_chains`.
3. `feat/p19-key-pools` — D6 (pools): `api_key_env_vars` with the name
   rule, `set_provider_key_pool`, `key_slot` in adapters, `Retry-After`,
   429 rotation without sleep, auth-error slot cooldown, preflight
   `provider_pools`.
4. `feat/p19-image-generate` — D7: `IMAGE` capability, adapters (fake,
   OpenAI-compatible images endpoint, OpenRouter from documented-shape
   fixtures), gateway `generate_image`, ai_core `0020` (`image` budget),
   new `media` app (`ImageJob`, `GeneratedImage`, tool, worker, views,
   trash/restore, retention and purge beats, storage/count caps),
   `purge_trash` `image_ids`, import contracts, `/media` page, preflight
   `image`, runbook list of candidate local servers with licences (owner
   installs).
5. `feat/p19-tts-voices` — D8: catalogue rows, `VoicePreference`,
   `voice.preference_changed`, voices/preferences/preview API, settings UI,
   preflight `voice_catalogue`.
6. `chore/p19-closeout` — e2e `ops/tests/test_providers_media_e2e.py`
   (chain fallback, 429 rotation, personal call never local → cloud,
   budget exhausted mid-chain falling to local, image card → approve →
   stored → trash → restore → purge card, voice preference used by a voice
   turn); `AI_BUDGET_OVERRUN_SINCE`; runbook
   `docs/runbooks/providers-media.md` (owner steps: prices and ceilings for
   existing rows, `max_output_tokens`, chains, pools, `--cost-probe`,
   enabling `openrouter-image` and `--image-calls`, installing a local
   image server, adding voices; the "before deploying 1b" step; owner-opt-in probes (`FRIDAY_OWNER_PROBE`); `max_connections` for two connections per thread; the L2 change; budgets; retention;
   preflight rows; the monthly go/no-go table; residual risks); v2 plan §G.

## Tests (every branch)
- **Permission matrix (role × endpoint)** for every new API: media image
  list/get/keep/trash/restore, image card create/approve, voices list,
  preferences put, preview — owner, member, viewer of a company
  workspace, outsider, anonymous, each PAT kind (all refused but the
  owner's web session), and channel/voice/MCP refusals where stated.
- **Scope:** images and voice preferences never cross a workspace; a
  company workspace cannot create an image card in v1.
- **Accounting:** one row per adapter request; exactly one final row per
  call, returned and passed to `on_usage` once; `Message.model_usage` is
  the final row; a retry-then-success writes failed attempt rows plus the
  final row; streaming fallback before the first chunk writes one row per
  attempt; budget refusal and no-provider stay one final row; the
  migration leaves old rows `is_final=True`, `attempt=1`, `call_id` null;
  no key value in any row, log or exception (slot index only).
- **Readers:** one test per D2 table row (HUD calls vs cost split,
  `_provider_status` with `in_flight`/`lost`/`invalid_output`, voice
  receipt seconds not doubled on an audio fallback, eval spend and
  `compression_totals` counted once, cost correction on the right row).
- **Locality:** backfill per seeded row; `.local` and empty `base_url` are
  cloud; a `local` row edited to a cloud host is treated as cloud at the
  next call; `set_provider_locality` audited and refuses a non-loopback
  `--local`.
- **Fallback exercised (go/no-go):** chain order honoured; primary fails →
  secondary serves (`chain:1`); every chain entry fails → final failure
  row; cooldown skips a failing provider and recovers after the window;
  hints order by cost/latency/quality as specified; no chain/hint →
  selection unchanged (pinned).
- **Never to cloud (L2/L3):** the three pinned cases of D5 (non-personal
  unchanged; personal with a personal-allowed cloud primary and no chain
  unchanged; local → cloud fallback dropped); a local primary is never
  followed by a cloud row through chain, tier, priority, hint, route or
  pool; L3 refuses a cloud primary; `only_provider` cannot bypass L1/L3;
  an image card marked `local` never uses a cloud row.
- **Max tokens:** the Anthropic request is unchanged (1024 default); an
  OpenAI-compatible request without `max_output_tokens` is byte-identical
  to today; with it, `max_tokens` is sent only when the caller sent none;
  `params` is never mutated.
- **Pools:** a 429 on slot 0 moves to slot 1 with no sleep; `Retry-After`
  honoured and capped; all slots cooling → next provider; `auth_error`
  cools one slot only; eligibility with only slot 2 set; denied and
  malformed env var names refused by the command and by preflight.
- **Budgets:** a metered row without a ceiling is skipped for a budgeted
  purpose and served for an unbudgeted one; a call whose worst case would
  break a cap is refused before the call; a metered fallback is checked
  again with the primary's attempt included; an exhausted cloud budget
  falls through to an unmetered entry. Dedicated reservation tests
  (`transaction=True`, `databases=["default", "ai_reservations"]`, the
  alias switched back from the test-settings `default`): **the caller
  holds an open atomic block on `default`, the primary fails, the
  fallback fits and is served** (the primary's committed attempt row is
  counted, not hidden); the caller then rolls back and no row is left
  `in_flight`; concurrent metered calls (two threads, real Postgres) never
  end a window over its limit; no advisory lock is held during the
  (mocked, delayed) provider call; a caller holding `FOR UPDATE` makes
  the reserve step time out into a `budget_unavailable` skip, not a hang;
  the alias down → no provider call and one `reservation_unavailable`
  final row; the alias is closed at request end; a disconnected stream
  closes its reserved row. `in_flight` rows are closed by the beat; the
  overrun row grades a seeded reservation overrun FAIL, a seeded
  correction overrun WARN, and a `lost` row neither as a correction; every
  corrected row type keeps `estimated_cost_before_correction` and
  `reserved_estimate_usd`; the `image` budget refuses and nothing is
  stored.
- **Test wiring:** the `AI_RESERVATION_DB_ALIAS="default"` override is
  active in ordinary tests and switched off in the dedicated ones.
- **Upgrade path:** `--fill-ceilings --dry-run` lists each unpriced cloud
  row with the budgeted purposes it serves and writes nothing; without
  `--dry-run` it fills only rows lacking price and ceiling, audited; a
  priced row is never touched; `provider_pricing` shows the table until
  then.
- **No live calls:** the autouse guard refuses a non-loopback
  `connect`/`connect_ex` (a test proves it fires) and leaves injected
  resolvers alone; a `browser_live`/`sandbox_live`/`srt` exemption applies
  only to its marker with its env values set (an unmarked test cannot use
  it); every `PROVIDER_KEY_ENV_VARS` name is unset inside tests and the
  tuple covers every seeded name; preflight: local/fake pinned rows PASS by
  default (`test_preflight.py` unchanged), a cloud row without
  `FRIDAY_OWNER_PROBE=1` + `yes` makes no gateway call and prints `WARN …
  owner step`, with the variable but no TTY it still skips,
  `--no-model-calls` keeps its text; `run_preflight()` called directly
  keeps its defaults.
- **Locality function:** `only_provider` pins and normal selection give
  the same `effective_locality` for an edited `base_url`.
- **Image output:** oversized, wrong type (SVG/HTML/GIF), out-of-range
  dimensions and each truncation case (no `IEND`, no `FFD9`, bad RIFF
  size) are dropped `invalid_output`; actual dimensions recorded; the
  served response carries `nosniff`, the CSP and the signature's type;
  list views never load the bytes; the image never reaches a gateway
  `complete` call.
- **Trash / retention:** trash and restore are reversible; only
  `purge_trash` `image_ids` and the retention beat hard-delete; expiry
  moves to trash, never deletes; storage cap refuses new cards and deletes
  nothing.
- **Voice:** preference used by `synthesize_sentence`; an ineligible
  preference falls back to the route; a preference change writes exactly
  one `voice.preference_changed` row; no utterance writes an audit row.
- **Frontend (vitest):** `/media` grid states (empty, image, trashed,
  restore, keep) and the voice select + preview control.
- **Unattended:** `generate_image` and the image job are denied inside an
  unattended run; a flow can only propose a card.
- **Mockable, no live calls:** every test uses fake adapters or
  `httpx.MockTransport` with hand-written fixtures of documented shapes
  (doc URL + date in each fixture); no test, script or agent step calls a
  real provider with the owner's keys or downloads/runs a model or server
  (rule 5 and this phase's policy). Live probes are owner-only preflight
  flags.
- `uv run ruff check . && uv run ruff format --check . && uv run
  lint-imports && uv run pytest` and `vitest` green before each merge
  (each parallel run with its own `DJANGO_TEST_DATABASE_NAME`).

## Deferred
Provider keys in the encrypted vault (needs an install-wide, ai_core-owned
store; env only for now); chains/hints editable in a UI or the database;
mid-stream fallback; semantic caching; a latency SLO per purpose; image
editing, inpainting, variations and `n > 1`; images as model input
(vision) and images sent to channels; image cards from company
workspaces, channels or voice; video and music generation; voice cloning
(not planned: a cloned voice of a real person is out of scope, not merely
later); streaming TTS and cloud realtime (the ADR-003 "second amendment");
OpenRouter's `openrouter/auto` quality routing as a Friday hint.

## Go / no-go (owner)
Before deploying 1b: the owner has run `seed_ai_defaults --fill-ceilings
--dry-run` and either filled (and verified) the ceilings or recorded that
the listed budgeted purposes may reroute. Before the month starts: every
existing cloud row has a verified price or ceiling (seeded placeholders
reach new rows only), and
`AI_BUDGET_OVERRUN_SINCE` is set. Over one calendar month:
`ai_budget_overrun` PASS — no window graded FAIL "reservation", no stale
`in_flight` row (a WARN "correction" is recorded with its amount and
reviewed, not a failure by itself); `provider_pricing` PASS (no invisible
metered spend). The owner records the month's result in the runbook's
go/no-go table (`WARN … owner step` rows from `make preflight` are not
failures; cloud evidence comes from `make preflight-owner`). Fallback
exercised in tests: the chain, pool-rotation,
never-to-cloud and budget-mid-chain suites green in CI, plus one owner
drill recorded in the runbook (stop Ollama: a personal chat fails closed, a
non-personal chat falls back along its chain, every attempt visible as its
own row on the HUD). At least one local image generated through a card,
trashed and restored from `/media`; the owner has picked and previewed a
second voice. Enabling any cloud image or voice row, adding pool keys,
setting prices/ceilings, running live probes and installing local servers
or models remain the owner's steps.

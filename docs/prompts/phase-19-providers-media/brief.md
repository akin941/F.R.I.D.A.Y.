# Phase 19 — Providers and media (brief)

Status: written 2026-12-06 after Phase 18 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 19). Integration branch:
`integ/phase-13`. Not started; every branch below is reviewed by an
independent Sonnet reviewer (APPROVE) before it merges. Everything stays on
this Mac: no new sidecar is required, no new published port, no new
listener. A local image server, if the owner runs one, is a host process on
loopback like the speech server (`docs/runbooks/voice-setup.md`); cloud
providers stay opt-in by an env key **and** an owner step, exactly as today.
ADR-023 (Proposed) lands with branch 1.

## Goal
Make the single gateway door sturdier and more honest without widening it:
a purpose can name an ordered fallback chain (primary → secondary → …), a
provider can carry a small pool of the owner's own keys that rotates on a
429, and routing can prefer cost, latency or quality — while **every
provider attempt is its own `ModelUsage` row**, budgets hold **across** the
attempts of one call (no window ends a month over its limit), and a
personal-data or local-only call **never** falls back to a cloud provider.
On top of that door: `image.generate` (a local model first, OpenRouter only
when the owner enables it) as a gated tool with its own monthly budget and
ADR-009 storage semantics, and more TTS voices the owner can pick and
preview.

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
  Readers that count rows as calls: `hud/services.py:166` `cost_section`
  (calls, failed calls), `voice/services.py:269` `usage_receipt`,
  `memory/evals/runner.py:109`/`:178`; `assistant.Message.model_usage` is a
  `OneToOneField` (`assistant/models.py:150`) — it must stay the final row.
- **Retries and 429.** `AI_MAX_RETRIES` 2 and `AI_RETRY_BACKOFF_SECONDS`
  0.5 (`base.py:562`); each provider is tried `max_retries + 1` times with
  a sleep (`gateway.py:869`–`:877`; same loop in `embed` `:317`, audio
  `_run_audio` `:567`, stream first-chunk `:949`). A 429 is
  `AdapterError("rate_limit", retryable=True)`
  (`ai_core/adapters/openai_compat.py:43`, `anthropic.py:15`), so today a
  429 sleeps and retries **the same key** three times before falling back.
  `Retry-After` is not read. Once a stream has yielded, errors are terminal
  (`:1025`–`:1032`).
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
- **There is no `ProviderConfig`.** The provider table is
  `ai_core.ModelProvider` (`models.py:7`): `provider_type`
  anthropic/openai_compatible/fake, `capability` chat/embedding/stt/tts
  (no image), `model_id`, `base_url`, `priority`, `is_active`, token prices,
  `price_per_audio_second`, `price_per_mchar`, `personal_data_allowed`
  (`:49`, changed only by the audited `manage.py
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
  `budgets.find_refusal` never refuses them (`budgets.py:108`, `:110`). The chat
  adapter ignores OpenRouter's reported `usage.cost`
  (`openai_compat.py:102`–`:120`; only STT/TTS read it, `:235`, and
  `ai_core/tasks.py:31` corrects audio rows only). The HUD's `local_only`
  badge is "no row with cost > 0" (`hud/services.py:184`), so OpenRouter
  traffic shows as local.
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
  concurrent calls can both pass"). A refusal is one row
  `error_type="budget_exceeded"`, `routing_reason="budget:<name>:<window>"`.
  There is no weekly window (weekly caps are daily windows on one day).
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
  (`gateway.py:224`); every tiered or untiered purpose must be classified
  `COMPRESSION_BYPASS` (`:48`) / `ELIGIBLE` / `NOT_APPLICABLE`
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
  (`pyproject.toml:707`) and nothing imports `voice` (`:727`).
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
the Django cache (Redis) and `ModelUsage`, never in another app; the two
new audited commands get the same narrow `→ audit.services` exemption as
the existing one. Each branch adds its contracts; the reviewer runs
`uv run ruff check . && uv run lint-imports`.

### D2 — Every attempt is its own `ModelUsage` row
- New fields on `ModelUsage` (migration, no data rewrite): `call_id`
  (UUID, null for old rows, indexed), `attempt` (small int, default 1),
  `is_final` (bool, default True — every existing row is a final row).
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
  no-provider failure stay one final row each.
- `record_external_usage` is unchanged (one final row; no attempts).
- **Readers.** `budgets.spent` sums **all** rows (attempt cost is real
  spend); `hud.cost_section` counts calls and failed calls over final rows
  and cost over all rows; `hud._provider_status` reads attempt rows (a
  failing primary becomes visible even when the fallback served);
  `voice.usage_receipt` and `memory.evals.runner` sum cost over all rows
  of the call. The branch greps every `ModelUsage` reader (production and
  `ops`) and states the choice per reader in the PR.
- The gateway docstring (`gateway.py:3`) and ADR-003's wording are brought
  in line: ADR-023 records that the 2026-11-20 amendment is now
  implemented, and that "one gateway call" is `call_id`.

### D3 — Pricing honesty (budgets can only cap what they can see)
- The chat adapter reads OpenRouter's reported cost: the request asks for
  usage accounting and `AdapterResult` gains `reported_cost` /
  `generation_id` (the audio fields' pattern), so an `openrouter` chat row
  records the provider's own figure; when absent, the configured price
  applies and `correct_usage_cost` (`ai_core/tasks.py`) also corrects chat
  rows marked `cost_source="configured_price"`. The exact request field and
  response shape are confirmed by a recorded spike against OpenRouter's
  current API in branch 1 (fixture in `ai_core/tests/fixtures/`); the
  adapter follows the spike, not this brief.
- Every **cloud** row (D5 locality) that is active must be priced or
  report its cost: preflight `provider_pricing` FAILs on an active,
  keyed, unpriced cloud row whose adapter has no reported-cost support,
  and `seed_ai_defaults` gains placeholder list prices for the seeded
  cloud chat rows (created rows only; owner edits win, as always). Prices
  are owner-editable in the admin.
- `hud.cost_section.local_only` becomes "no final row today served by a
  cloud row" (locality, not cost).

### D4 — Budgets hold across fallbacks (no window over its limit)
- **Per-attempt check.** The entry check stays (a spent window refuses
  before any selection, as today), and every **priced** attempt is checked
  again against that attempt's own candidate, its own estimate and the
  spend of the attempts before it.
- **Worst-case estimate for chat and embeddings.** Input tokens ≈
  characters / 4 over the messages; output tokens = the call's
  `max_tokens`, and a priced call without one gets
  `AI_DEFAULT_MAX_OUTPUT_TOKENS` (4096) set by the gateway so the worst
  case is bounded; cost = the candidate's prices. Images: `price_per_image
  × n` (D7). Audio: unchanged (`_audio_unit_cost`).
- **Reservation.** For a priced attempt only, the gateway takes a
  transaction-scoped Postgres advisory lock per covering budget (sorted by
  name, no deadlock), re-reads spend, and inserts the attempt row
  **before** the adapter call with `estimated_cost = estimate`,
  `success=False`, `error_type="in_flight"`; after the call it updates
  that same row with the real tokens/cost/outcome. Concurrent priced calls
  therefore see each other's reservations and cannot jointly overshoot.
  Unpriced (local, fake) attempts take no lock and are written after the
  call, as today — the local hot path does not change. A row left
  `in_flight` by a lost worker keeps its estimate (conservative) and is
  closed to `error_type="lost"` by a beat (`ai_core.tasks.close_stale_
  attempts`, every 15 min, rows older than 30 min).
- **Refusal inside a chain.** A priced candidate that would break a cap is
  skipped (`context_report["attempts"]` entry `skipped:budget:<name>`; no
  row — nothing was attempted) and the chain continues with the next
  candidate, so an exhausted cloud budget falls through to an unpriced
  local entry when one is in the chain. Only when no candidate remains is
  the final row `budget_exceeded`.
- Residual stated in ADR-023: a provider-reported cost above the worst-case
  estimate (provider-side surcharge) can still exceed a window; the
  overrun preflight row (D10) makes it visible, and the reservation keeps
  it to that one call.

### D5 — Locality and the never-to-cloud rule
- `ModelProvider.locality` ∈ `local | cloud` (migration backfill: `fake`
  rows and the seeded local rows `ollama-local`, `ollama-embedding`,
  `voice-*-local*` → `local`; every other row → `cloud`). Read-only in the
  admin; changed only by `manage.py set_provider_locality <name>
  --local|--cloud` (audited `ai_core.provider_locality_changed`, refuses
  `--local` for a row whose `base_url` host is not loopback,
  `host.docker.internal` or a `.localhost`/`.local` name).
- **L1 (unchanged):** `personal_data=True` → only `personal_data_allowed`
  rows, fail closed.
- **L2 (new): a personal-data call never falls back to a cloud row.** A
  cloud row the owner allowed for personal data may serve a personal call
  only as the **first** entry of that purpose's explicit chain or language
  route (the owner's deliberate choice, e.g. `tr` → `openrouter-tts`); it is
  never reached by fallback, priority, tier or hint. If the primary of a
  personal call is local, every later candidate must be local. This
  changes today's TTS fallback (local route → enabled `openrouter-tts`)
  and is stated in ADR-023.
- **L3 (new): local-only calls.** `complete/embed/generate_image(...,
  local_only=True)` and `settings.AI_LOCAL_ONLY_PURPOSES` (default empty;
  the owner may list purposes) admit `local` rows only, primary included,
  fail closed (`routing_reason="local_only_required"`). A card marked
  "yalnızca yerel" (D7) executes with `local_only=True`.
- Locality is evaluated on the rows fetched for **this** call (no cache),
  like the personal-data flag today. `only_provider` pins still obey
  L1/L3.

### D6 — Chains, hints, cooldowns and key pools
- **Chains.** `settings.AI_ROUTING_CHAINS` (`purpose → [provider name,
  …]`, at most `AI_ROUTING_MAX_CHAIN` = 4 entries; parsed from
  `AI_ROUTING_CHAINS_JSON`, default `{}`), validated at startup and by
  preflight (every name an existing row of the purpose's capability, no
  duplicates, L2/L3 not violated by construction). With a chain the order
  is the chain's, filtered by eligibility (L1/L3, active, keyed, not
  cooling down); `routing_reason="chain:<i>"`. A purpose without a chain
  keeps today's behaviour **byte for byte**: tier/priority order, primary +
  one fallback (a regression test pins this).
- **Hints.** `settings.AI_ROUTING_HINTS` (`purpose → cost | latency |
  quality`, default `{}`) orders candidates of a purpose **without** a
  chain, inside today's tier-first ordering: `cost` = cheapest worst-case
  estimate first (local/unpriced first); `latency` = lowest p50
  `latency_ms` of successful attempt rows of that provider over 24 h (≥ 5
  samples, else priority); `quality` = strong > mid > cheap tier
  membership, then priority. `routing_reason="hint:<kind>"` /
  `fallback:<n>`. A hint never adds a provider that eligibility removed.
- **Cooldown (circuit breaker).** After `AI_PROVIDER_FAILURE_THRESHOLD`
  (3) consecutive retryable failures a provider is skipped for
  `AI_PROVIDER_COOLDOWN_SECONDS` (60) — a cache key per provider id, no
  DB writes; skipped entries appear in the final row's attempts summary
  (`skipped:cooldown`). Pinned preflight calls ignore cooldowns.
- **Key pools.** `ModelProvider.api_key_env_vars` (JSON list of env var
  **names**, ≤ 8, each `^[A-Z][A-Z0-9_]{0,99}$`; slot 0 is the existing
  `api_key_env_var`). Values only in env — never the database, the vault,
  a log, an audit row or a `ModelUsage` row (only the slot index). A row
  is eligible when any slot's env var is set. Changed only by the audited
  `manage.py set_provider_key_pool <name> VAR …` (admin read-only).
  Sticky selection: the first slot not cooling down. On `rate_limit` the
  attempt row is written, that slot cools down for the provider's
  `Retry-After` (parsed by the adapter, capped at 300 s; default 60 s) and
  the **next slot is tried at once, without the backoff sleep**; when
  every slot is cooling, the chain moves to the next provider. An
  `auth_error` on a slot cools that slot for 1 h and continues (one
  revoked key does not kill the pool) and is surfaced by preflight.
  Other retryable errors keep today's retry/backoff on the same slot.
  Pools are for the owner's **own** keys within each provider's terms;
  the runbook says so, and the default pool size is 1.
- `get_adapter(provider, key_slot=…)` passes the slot; `BaseAdapter.
  _api_key` reads that slot's env var. Streaming: chain/pool/fallback apply
  only until the first chunk (unchanged rule).
- Compression stays sized for the first candidate; a chain whose later
  entries have smaller context windows is a preflight WARN (`routing_
  chains`), not a runtime check.

### D7 — `image.generate` (gated, budgeted, stored under ADR-009)
- **Gateway.** `ModelProvider.Capability.IMAGE`, `price_per_image`
  (Decimal, part of `is_priced`); `BaseAdapter.generate_image(prompt, *,
  params, purpose) → ImageAdapterResult(images: list[bytes], content_type,
  reported_cost, generation_id)`; `InferenceGateway.generate_image(purpose,
  prompt, *, params, actor, workspace, personal_data, local_only,
  budget_session, only_provider, on_usage)` with D2–D6 semantics (attempt
  rows, reservation, chains, L1–L3). The fake adapter returns a tiny
  deterministic PNG. `image.generate` joins `AI_UNTIERED_PURPOSES`
  (capability selects), `COMPRESSION_NOT_APPLICABLE`, and
  `test_purpose_coverage.GATEWAY_CALLS` gains `generate_image`.
- **Providers.** `image-local`: an OpenAI-compatible
  `/v1/images/generations` server the owner runs on loopback (a host
  process, chosen and licence-recorded in the runbook; the branch's spike
  picks one that runs on Apple silicon), seeded only when
  `IMAGE_LOCAL_API_KEY` (non-secret placeholder, the `VOICE_API_KEY`
  pattern) is set, `locality=local`, `personal_data_allowed=True`, cost 0.
  `openrouter-image`: seeded **disabled**, `cloud`, not personal-allowed,
  with a placeholder `price_per_image`; the owner enables it in the admin.
  OpenRouter's image-output request/response shape is taken from a
  recorded spike (fixture), not from this brief.
- **Output checks.** Each image ≤ `IMAGE_MAX_BYTES` (8 MB); type decided
  by signature (PNG/JPEG/WebP only — never SVG or anything with script),
  dimensions read from the header with the standard library (no new image
  dependency), must match the requested size within the closed set
  `IMAGE_SIZES` (`512x512`, `1024x1024`, `1024x1536`, `1536x1024`);
  anything else is `invalid_output` and the bytes are dropped. `n = 1` in v1.
- **The tool.** `media.image_generate`, a `ToolSpec` registered by
  `MediaConfig.ready()` (the `code_run` pattern): card arguments `prompt`
  (≤ 1000 chars; control and invisible format characters refused, the
  `code_run` rule), `size` (closed set), `provider_class` ∈ `local` (default)
  | `any` (offered only when an active cloud image row exists and the
  source conversation is not `personal_data`/private). The card shows the
  exact prompt, size, provider class, the estimated cost of the dearest
  eligible candidate and the month's `image` budget left. Proposed by a
  web chat turn or a person on the web (`origin=human`) or an approved
  flow's `approval` step (`origin=flow`, literals only); channels, voice,
  agents, delegates, the harness and MCP are refused (`request_origins`,
  `request_channels`). Decided on `/approvals` over the web by the personal
  workspace's owner only (`authorize_decision`). Personal workspace only in
  v1. Never runs inside an unattended run (`deny_if_unattended`).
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
  Served by `GET /api/v1/media/images/<id>` (owner, web, own workspace;
  `Content-Type` from the signature, `X-Content-Type-Options: nosniff`,
  `Content-Disposition: inline`, `Cache-Control: private`), through the BFF.
- **ADR-009 semantics.** Owner trash/restore over the web (reversible,
  `deleted_at`); permanent early purge only through `purge_trash` with a
  new `image_ids` key (gate-class); trashed images are purged by the
  retention beat after `TRASH_RETENTION_DAYS`. **Retention:** an image not
  marked `kept` moves to trash after `IMAGE_RETENTION_DAYS` (90) —
  a trash move, not a delete — so it stays restorable for another 30 days.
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
  selects the voice by model id, a voice is a row. The runbook lists how
  to pull a voice into speaches and records each voice's model-card
  licence. Cloud voices: `OPENROUTER_TTS_VOICES` (closed list of voice ids
  for `openrouter-tts`, default the current `alloy` only), usable only
  while that row is active and personal-allowed (the existing d2 step).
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
- UI: the voice section of the settings page (language → voice select,
  preview button). Live voice (nodes) uses the same preference.

### D9 — ADR-023 (Proposed), settings, prompts
- **ADR-023 "Provider routing v2 and generated media"** (Proposed, branch
  1; branches 2–5 amend it as they land): per-attempt accounting with
  `call_id`/`is_final` (implements the ADR-003 2026-11-20 amendment and
  corrects the gateway's one-row wording); worst-case estimates and
  priced-attempt reservations; locality and L1–L3; chains/hints/cooldowns;
  env-only key pools (why not the vault); `image.generate` as a gated tool
  with ADR-009 storage and retention; voice preferences as web-only owner
  settings. Builds on ADR-003, ADR-004, ADR-005, ADR-009, ADR-010
  decision 5, ADR-015.
- New settings in `.env.example` with safe defaults (all named above; no
  values for keys). No new prompt templates (image prompts are owner text,
  sent as is). Every new purpose classified for compression and the
  purpose-coverage test.

### D10 — Preflight
- `provider_pricing` (D3): every active, keyed cloud row is priced or
  reports cost, else FAIL.
- `routing_chains` (D6): chains and hints valid; L2/L3 hold by
  construction; context-window mismatch WARN; cooling providers listed.
- `provider_pools` (D6): per pool slot, env var set or WARN; one pinned
  call per slot only with `--pool-calls` (it costs money).
- `ai_budgets`: every purpose a priced eligible row could serve is covered
  by an active `AIBudget`, else WARN with the list.
- `ai_budget_overrun` (the go/no-go): for the current and the previous
  calendar month, no daily/monthly window of any budget has `spent >
  limit`; no `in_flight` row older than 30 min. FAIL otherwise, naming the
  budget and window.
- `image` (D7): rows, `image` budget, the retention/purge beats scheduled,
  storage used vs cap; `provider:image-local` pinned round trip (local
  only; a cloud image row is checked only with `--image-calls`).
- `voice_catalogue` (D8): every catalogue row and preference names an
  eligible row; extends `voice_routes`.
- `check_providers` covers the `image` capability and pool slot 0.

## Branches (in order; each reviewed by an independent Sonnet reviewer,
APPROVE before merge into `integ/phase-13`)
1. `feat/p19-attempt-accounting` — D2, D3, D4 + ADR-023 (Proposed):
   `call_id`/`attempt`/`is_final`, one row per adapter request, reader
   audit (budgets, HUD, voice receipt, evals), OpenRouter chat reported
   cost (spike fixture) and cost correction for chat, seeded placeholder
   prices, worst-case estimates, priced-attempt reservations with
   advisory locks, the `close_stale_attempts` beat, preflight
   `provider_pricing`, `ai_budgets`, `ai_budget_overrun`. Lands first:
   every later branch depends on per-attempt rows and cross-attempt
   budgets.
2. `feat/p19-routing-chains` — D5, D6 (chains, hints, cooldowns):
   `locality` + `set_provider_locality`, L2/L3 (`local_only`,
   `AI_LOCAL_ONLY_PURPOSES`), `AI_ROUTING_CHAINS`/`AI_ROUTING_HINTS`,
   cooldown breaker, preflight `routing_chains`; the TTS fallback change
   (L2) with its test.
3. `feat/p19-key-pools` — D6 (pools): `api_key_env_vars`,
   `set_provider_key_pool`, `key_slot` in adapters, `Retry-After`, 429
   rotation without sleep, auth-error slot cooldown, preflight
   `provider_pools`.
4. `feat/p19-image-generate` — D7: `IMAGE` capability, adapters (fake,
   OpenAI-compatible images endpoint, OpenRouter per spike), gateway
   `generate_image`, ai_core `0020` (`image` budget), new `media` app
   (`ImageJob`, `GeneratedImage`, tool, worker, views, trash/restore,
   retention and purge beats, storage/count caps), `purge_trash`
   `image_ids`, import contracts, `/media` page, preflight `image`.
5. `feat/p19-tts-voices` — D8: catalogue rows, `VoicePreference`, voices/
   preferences/preview API, settings UI, preflight `voice_catalogue`.
6. `chore/p19-closeout` — e2e `ops/tests/test_providers_media_e2e.py`
   (chain fallback, 429 rotation, personal call never on cloud, budget
   exhausted mid-chain falling to local, image card → approve → stored →
   trash → restore → purge card, voice preference used by a voice turn);
   runbook `docs/runbooks/providers-media.md` (owner steps: prices,
   chains, pools, enabling `openrouter-image`, running a local image
   server, adding voices; budgets; retention; preflight rows; residual
   risks); v2 plan §G.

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
  attempt; budget refusal and no-provider stay one final row; no key value
  in any row, log or exception (slot index only).
- **Fallback exercised (go/no-go):** chain order honoured; primary fails →
  secondary serves (`chain:1`); every chain entry fails → final failure
  row; cooldown skips a failing provider and recovers after the window;
  a purpose with no chain/hint selects exactly as before (pinned
  regression); hints order by cost/latency/quality as specified.
- **Never to cloud:** a personal call with a local primary never reaches a
  cloud row through chain, tier, priority, hint, route or pool, even when
  that cloud row is personal-allowed; L3 refuses a cloud primary;
  `only_provider` cannot bypass L1/L3; the TTS local route no longer falls
  back to `openrouter-tts`; an image card marked `local` never uses a
  cloud row.
- **Pools:** a 429 on slot 0 moves to slot 1 with no sleep; `Retry-After`
  honoured and capped; all slots cooling → next provider; `auth_error`
  cools one slot only; eligibility with only slot 2 set.
- **Budgets:** a chat call whose worst case would break a cap is refused
  before the call; a priced fallback is checked again with the primary's
  attempt cost included; an exhausted cloud budget falls through to a
  local entry; concurrent priced calls (two threads, real Postgres) never
  end a window over its limit; `in_flight` rows are closed by the beat;
  `ai_budget_overrun` FAILs on a seeded overrun and PASSes otherwise; the
  `image` budget refuses and nothing is stored.
- **Image output:** oversized, wrong type (SVG/HTML/GIF), wrong size and
  truncated bytes are dropped `invalid_output`; the served response
  carries `nosniff` and the signature's type; the image never reaches a
  gateway `complete` call.
- **Trash / retention:** trash and restore are reversible; only
  `purge_trash` `image_ids` and the retention beat hard-delete; expiry
  moves to trash, never deletes; storage cap refuses new cards and deletes
  nothing.
- **Unattended:** `generate_image` and the image job are denied inside an
  unattended run; a flow can only propose a card.
- **Mockable:** every test uses fake adapters or `httpx.MockTransport`
  (no real LLM or image call in CI, rule 5); the OpenRouter spike fixtures
  are recorded responses with no key in them.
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
Over one calendar month: `ai_budget_overrun` PASS — no daily or monthly
window of any budget ended over its limit and no stale `in_flight` row;
`provider_pricing` PASS (no invisible cloud spend). Fallback exercised in
tests: the chain, pool-rotation, never-to-cloud and budget-mid-chain suites
green in CI, plus one owner drill recorded in the runbook (stop Ollama: a
personal chat fails closed, a non-personal chat falls back along its
chain, every attempt visible as its own row on the HUD). At least one
local image generated through a card, trashed and restored from `/media`;
the owner has picked and previewed a second voice. Enabling any cloud
image or voice row, adding pool keys and setting prices remain the owner's
steps.

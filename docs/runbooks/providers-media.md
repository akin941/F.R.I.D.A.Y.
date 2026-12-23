# Runbook — providers and media (Phase 19)

Status: written with `chore/p19-closeout` (2026-12-10), after all six
Phase 19 branches merged into `integ/phase-13` (ADR-023, Proposed; becomes
Accepted on the owner's review). It gathers every owner step of the phase in
one place. The image page `docs/runbooks/providers-media-images.md` is
folded into §6 below (the old page now only points here).

**Everything here that sets a price, adds a key, enables a cloud row, runs
a live probe, installs a server or pulls a model is an owner step.** The
implementing agents made no call with a provider key, downloaded nothing and
ran no server or model: provider request/response shapes are hand-written
fixtures from each provider's documentation (URL and date in each fixture's
header), and the live confirmation is yours (the probes in §3). Agents and
CI run `make preflight` / `--no-model-calls` only.

Contents: 1 what changed · 2 before deploying 1b · 3 owner-opt-in probes ·
4 prices, ceilings, output caps · 5 chains, hints, pools · 6 images ·
7 voices · 8 budgets and retention · 9 Postgres connections · 10 preflight
rows · 11 go/no-go (monthly table, drill) · 12 residual risks.

## 1. What changed (one paragraph per branch)

- **1a — every attempt is its own row.** Each adapter request (each retry,
  each fallback, each pool key) writes its own `ModelUsage` row; the rows of
  one gateway call share a `call_id` and exactly one is `is_final` (the
  served attempt, or the last one on total failure). Calls/failed counts
  read final rows; tokens and cost read every row, so the HUD now shows a
  failing primary even when the fallback served. `ModelProvider.locality`
  (`local` | `cloud`) is re-checked at every call from `base_url`
  (loopback or `host.docker.internal` only; `.local` names are cloud) and
  changed only by the audited `manage.py set_provider_locality`.
- **1b — budgets hold across fallbacks.** A *metered* row (cloud, or
  priced) is reserved at its worst case before each attempt on a second
  Postgres connection (§9); a row with no price, no ceiling or (OpenAI-
  compatible chat) no output cap never serves a budgeted purpose (§2, §4).
- **2 — chains, hints, cooldowns, never-to-cloud.** Optional per-purpose
  chains and cost/latency/quality hints (§5). **Declared behaviour change
  (L2):** a personal-data call whose first row is local never falls back to
  a cloud row — e.g. the `tr` TTS route on `voice-tts-local` with
  `openrouter-tts` enabled behind it now fails the sentence instead of
  sending its text to OpenRouter (`docs/runbooks/voice-setup.md` § Cloud
  audio; since Phase 23 that row cannot serve speech at all). A
  non-personal call, and a personal call whose primary is a
  personal-allowed cloud row, select exactly as before.
  `AI_LOCAL_ONLY_PURPOSES` (L3) keeps purposes on this Mac, fail closed.
- **3 — key pools.** Several of your own keys for one provider, rotated on a
  429 without the backoff sleep (§5).
- **4 — images.** The gated `image_generate` tool, `/media`, Postgres
  storage with ADR-009 trash and retention (§6).
- **5 — voices.** Extra local voices, the owner's voice choice per language
  and a preview (§7).

The HUD health summary (last preflight run's pass/fail/warn counts) shows
more WARNs than before on an install with cloud rows: every cloud row of
`make preflight` is now `WARN … owner step: cloud call skipped`. Expected;
those rows are never go/no-go failures (§3).

## 2. Before deploying 1b (owner step — do this first)

The rows already on this Mac (`openai-primary`, `nvidia-nim`, `deepseek`,
`openrouter`, any row you added) were seeded **unpriced**. Seeded prices
reach **new** rows only (`get_or_create`), so without this step those rows
silently stop serving every purpose an active budget covers on the day 1b
is deployed (the calls reroute to local rows, or fail closed).

The checklist lives in `docs/runbooks/mac-session-handoff.md` § A3b; in
short:

1. `docker compose -f deploy/docker/compose.yml exec web uv run python
   manage.py seed_ai_defaults --fill-ceilings --dry-run` — lists each
   unpriced cloud row with the budgeted purposes it serves now (writes
   nothing).
2. Either run it without `--dry-run` (fills the placeholder ceilings and
   `max_output_tokens` 4096 onto rows that have neither a price nor a
   ceiling; audited `ai_core.provider_ceilings_filled`; a priced row is never
   touched) **and verify every value** (§4), or record that the listed
   purposes may reroute.
3. After deploying: `make preflight` — `provider_pricing` shows the same
   row → budgeted purposes table until you act; `ai_in_flight` must PASS.
4. Set `AI_BUDGET_OVERRUN_SINCE` (§11) — the go/no-go month counts from it.

| Date | `--dry-run` rows | Filled or "accept reroute" | Verified in admin |
|---|---|---|---|
| | | | |

## 3. Owner-opt-in probes (`FRIDAY_OWNER_PROBE`)

`make preflight` makes a pinned call only to **local** rows (fake, Ollama,
the speech server, `image-local`): they cost nothing and stay on this Mac.
Every **cloud** row prints `WARN provider:<name> owner step: cloud call
skipped` and is not called. `--no-model-calls` still means no model call at
all.

Cloud calls and every probe flag run only through

```bash
make preflight-owner PREFLIGHT_ARGS="<flags>"
```

which runs `manage.py preflight` interactively with `FRIDAY_OWNER_PROBE=1`;
the command then names the rows and the possible cost and waits for you to
type `yes`. Without a TTY, without the variable or without `yes`, nothing is
called. Never put `FRIDAY_OWNER_PROBE` in `deploy/docker/.env`.

| Flag | What it calls | Costs |
|---|---|---|
| (none) | one tiny pinned call per cloud row | one call per row |
| `--cost-probe` | one tiny call to `openrouter`; prints only whether a `usage.cost` field came back | one call |
| `--image-calls` | one small (512×512) image per active cloud image row | one image per row |
| `--pool-calls` | one tiny pinned call per set slot of every pooled row (any locality) | one call per slot |

Record each live result below. If a shape differs from its fixture
(`backend/ai_core/tests/fixtures/openrouter_chat_completion.json`,
`openrouter_images.json`, `rate_limit_429.json`), update the fixture in a
separate, reviewed commit.

| Date | Command | Output line(s) | Matches the fixture? |
|---|---|---|---|
| | `--cost-probe` | `cost_probe …` | |
| | `--image-calls` | `image_call:openrouter-image …` | |
| | `--pool-calls` | `pool_call:<row>:<slot> …` | |

## 4. Prices, ceilings and output caps for existing rows

Admin → Ai core → Model providers. Every price/ceiling field says "verify
against the provider's current price list" — the seeded figures
(`ai_core.metering.PLACEHOLDER_PRICES`) are placeholders on the high side,
never a vendor quote.

- **Metered** = effectively cloud, or any non-zero price. A metered
  chat/embedding row needs a non-zero price **or** a ceiling
  (`ceiling_input_price_per_mtok`, `ceiling_output_price_per_mtok`); an
  image row `price_per_image` or `ceiling_price_per_image`. The reservation
  uses `max(price, ceiling)`.
- **`max_output_tokens`** (OpenAI-compatible chat rows): the worst-case
  output for the estimate, and sent as `max_tokens` only when the caller
  sent none. Empty = the request is byte-identical to before, but the worst
  case is unknown, so the row never serves a budgeted purpose. Anthropic
  rows always send `max_tokens` (default 1024) and need nothing here.
- **OpenRouter chat and embedding rows** always ask for zero data retention
  and no data collection (Phase 23 D1); there is no switch. `manage.py
  set_provider_upstreams <row> <slug> …` also limits which upstream hosts may
  serve the row (audited; `--clear` removes the limit). Personal data
  needs that list to be non-empty before `set_provider_personal_data <row>
  --allow` accepts the row. A 404 from OpenRouter means no upstream meets the
  restrictions (or the model id is wrong); Friday does not retry it.
- Rows that report their own cost (OpenRouter's `usage.cost`) keep a
  configured price of 0 and a ceiling; the reported figure is written as
  `cost_source="provider"`, and a later lookup correction keeps
  `estimated_cost_before_correction` on the row.

| Row | Input / output per Mtok (or per image) | Ceiling | `max_output_tokens` | Verified on (date, source) |
|---|---|---|---|---|
| `openai-primary` | | | | |
| `nvidia-nim` | | | | |
| `deepseek` | | | | |
| `openrouter` | | | | |
| `openrouter-image` | | | — | |
| (rows you added) | | | | |

`make preflight` → `provider_pricing` PASS when every metered row has a
price or ceiling and a known output cap; WARN "verify" lists rows still at a
seeded placeholder.

## 5. Chains, hints, cooldowns and key pools

All env only, in `deploy/docker/.env`, then restart web and worker; invalid
JSON or a malformed chain refuses to start. Details and examples:
`docs/runbooks/mac-session-handoff.md` § A3c (chains) and § A3d (pools).

- `AI_ROUTING_CHAINS_JSON` — `{"purpose": ["row", …]}`, ≤ 4 rows, walked in
  order (`routing_reason="chain:<i>"`); rows not named are never
  candidates. Each attempt is its own row and each metered attempt is
  reserved, so an exhausted cloud budget falls through to an unmetered
  local entry (`skipped:budget:<name>` in the final row's attempts).
- `AI_ROUTING_HINTS_JSON` — `{"purpose": "cost"|"latency"|"quality"}` for
  purposes without a chain.
- `AI_LOCAL_ONLY_PURPOSES` — purposes that may reach local rows only.
- `AI_PROVIDER_FAILURE_THRESHOLD` (3) / `AI_PROVIDER_COOLDOWN_SECONDS` (60) —
  the circuit breaker; it only skips providers for chained/hinted purposes.
  It lives in the cache: shared by web and worker only with Redis
  (preflight `routing_chains:cache` WARNs on LocMem).
- `AI_MODEL_CONTEXT_WINDOWS_JSON` — optional `{model_id: tokens}`, so
  preflight can warn about a later chain entry with a smaller window
  (compression is sized for the first entry).
- **Key pools** — several of **your own** keys for one provider, within that
  provider's terms (never shared or borrowed keys). Values in env only
  (`OPENROUTER_API_KEY_2`, …); register the NAMES with `manage.py
  set_provider_key_pool <row> NAME …` (audited; `--clear` returns to one
  key). On a 429 the slot cools for `Retry-After` (≤ 300 s, default 60 s) and
  the next slot is tried at once; an auth error cools one slot for an hour.
  Every slot attempt is its own row naming only `key_slot`.

| Date | Chains / hints / local-only in use | Pools (row: slot names) | `make preflight` routing/pools rows |
|---|---|---|---|
| | | | |

## 6. Images (`image_generate`, `/media`)

### What exists

- **The gated tool `image_generate`.** A card (`/approvals`) shows the exact
  prompt, the size (`512x512`, `1024x1024`, `1024x1536`, `1536x1024`), the
  provider class (`Yalnızca yerel` = local only, the default; `Bulut dahil` =
  any, offered only while an active, keyed cloud image row exists), the
  ceiling-based estimate of the dearest candidate and the month's `image`
  budget left. Only the owner approves, over the web. A chat card is always
  local; `/media`'s "Yeni görsel" form may choose cloud. Channels, voice,
  agents, delegates, the harness, the CLI and MCP cannot propose it; an
  approved flow's `approval` step can only propose it.
- **`/media`** (owner, web): grid, keep (never auto-expires), trash,
  restore, open; "Kalıcı olarak sil" creates a `purge_trash` card
  (`image_ids`).
- **Rows** (`seed_ai_defaults`, created once): `fake-image-local` (behind
  `AI_FAKE_PROVIDER`), `image-local` (only when `IMAGE_LOCAL_API_KEY` is set;
  local, personal-allowed, cost 0) and `openrouter-image` (seeded
  **disabled**, cloud, not personal-allowed, placeholder ceiling 0.20 USD per
  image).
- **Output checks** (stdlib): PNG/JPEG/WebP only, by signature; ≤ 8 MB;
  truncation checks; each side 256–2048; anything else is `invalid_output`
  and dropped (a billed refusal keeps its cost and does not fall back).

### Owner step — choose and run a local image server (optional)

Friday's local adapter speaks the OpenAI images shape: `POST
{base_url}/images/generations` with `model`, `prompt`, `n`, `size` and
`response_format: "b64_json"`, answered by `{"data": [{"b64_json": …}]}`.
The server must answer **inline base64**: a URL-only answer is refused
(Friday never fetches a provider-chosen URL).

Candidates (read 2026-12-06 from their public documentation; verify the
current licence, Apple-silicon support and the `b64_json` answer before you
install anything):

| Server | Licence | OpenAI `/v1/images/generations` | Notes |
|---|---|---|---|
| LocalAI | MIT | Yes (documented; `size` supported) | Backends `stablediffusion-ggml` (stable-diffusion.cpp) and `diffusers`. Its docs show `data[0].url` answers: confirm `response_format: "b64_json"` works before relying on it. Check its macOS install notes for Metal. |
| stable-diffusion.cpp (`sd-server`) | MIT | Check the version you install | Native Metal build on Apple silicon; use only if its server answers the OpenAI shape with `b64_json`. |
| ComfyUI | GPL-3.0 | No (own API) | Would need a separate adapter — not supported in v1. |
| AUTOMATIC1111 WebUI | AGPL-3.0 | No (`/sdapi/v1/txt2img`) | Not supported in v1. |
| Draw Things | proprietary (free app) | No (A1111-style API) | Not supported in v1. |
| mflux (MLX) | MIT | No server (CLI) | Not supported in v1. |

Model weights carry their own licences — record the one you pick:

| Model | Licence (verify on its model card) |
|---|---|
| FLUX.1 [schnell] | Apache-2.0 |
| FLUX.1 [dev] | FLUX.1 [dev] Non-Commercial License |
| Stable Diffusion XL base 1.0 | CreativeML Open RAIL++-M |
| Stable Diffusion 3.5 (Large / Medium) | Stability AI Community License |
| Stable Diffusion 1.5 | CreativeML Open RAIL-M |

Then, in `deploy/docker/.env` (never committed):

```text
IMAGE_LOCAL_API_KEY=image-local           # a non-secret placeholder; the opt-in
IMAGE_LOCAL_BASE_URL=http://host.docker.internal:8090/v1
IMAGE_LOCAL_MODEL_ID=<the model id your server expects>
```

The server listens on the Mac's loopback only (no new published port, no
LAN listener). `make up`: `seed_ai_defaults` creates `image-local`. `make
preflight` then shows `provider:image-local` PASS (one small checked
512×512 image, a local call) and `image_rows` PASS.

| Date | Server / version | Licence | Model | Model licence | `provider:image-local` |
|---|---|---|---|---|---|
| | | | | | |

### Owner step — enable `openrouter-image` (optional, cloud, billed)

1. Pick a model from OpenRouter's image models and set
   `OPENROUTER_IMAGE_MODEL_ID` (the seeded default is the documentation's own
   example, `bytedance-seed/seedream-4.5`, unverified).
2. Check the per-image price on OpenRouter's current price list; set
   `price_per_image` or keep/adjust `ceiling_price_per_image` in the admin
   (a metered image row with neither never serves the budgeted purpose).
3. Enable the row in the admin (`is_active`). It stays **not**
   personal-data-allowed: only cards marked `Bulut dahil` (never a chat
   card) can reach it, and the prompt then leaves this Mac. **There is no
   no-retention promise for it.** Friday demands zero retention only on
   OpenRouter chat and embedding requests (Phase 23 D1); image requests do
   not carry that setting, so OpenRouter or the image provider may keep the
   prompt. Approve such a card only for a prompt you would let them keep.
   `set_provider_personal_data openrouter-image --allow` is refused.
4. Confirm the live shape once: `make preflight-owner
   PREFLIGHT_ARGS=--image-calls` (§3). Record the line in §3's table.

### Image go/no-go

At least one local image generated through a card, trashed and restored
from `/media`.

| Date | Card | Generated | Trashed | Restored |
|---|---|---|---|---|
| | | | | |

## 7. Voices (adding voices, the owner's choice)

The full procedure — pulling a Piper voice into speaches (an owner step:
nothing is downloaded for you), its licence table and
`VOICE_TTS_EXTRA_VOICES` — is `docs/runbooks/voice-setup.md` § 2a. In
short: pull the voice, add `<lang>:<model id>` to `VOICE_TTS_EXTRA_VOICES`
(`VOICE_API_KEY` must be set), reseed; each entry becomes a local, free
`voice-tts-<slug>` row.

Choose it on **`/settings/voice`** (owner, web session only): per language
the rows the gateway could use now, a **preview** (a fixed sentence, a
normal `voice.tts` call on the `audio` budget) and the choice. Each change
writes one `voice.preference_changed` audit row; a spoken request, a
channel, a PAT or a tool can never change it. A preference can only pick an
eligible row, an ineligible one falls back to the route, a local preferred
voice never falls back to cloud (L2), and a company conversation never uses
the personal choice. Cloud voice ids for `openrouter-tts` are the closed
list `OPENROUTER_TTS_VOICES`; since Phase 23 they are never offered, because
OpenRouter rows cannot serve speech (`voice-setup.md` § Cloud audio).

`make preflight` → `voice_catalogue` WARNs on a malformed entry, a missing
or ineligible row, a preference naming a row that cannot serve its
language, a voice id off its row's list, or a preference for a language
that no longer has a route.

| Date | Language | Second voice (row) | Previewed | Chosen |
|---|---|---|---|---|
| | | | | |

## 8. Budgets and retention

- `AIBudget` rows (admin → Ai core → AI budgets) cap named purposes; owner
  edits win over the seed. Relevant to this phase: `image`
  (`image.generate`, 3 USD/month, 0.5 USD/day), `audio` (`voice.stt`,
  `voice.tts`, preview included).
- **`total_monthly` covers every gateway call** (Phase 23 D3), plain `chat`
  included: 10 USD a month unless `AI_BUDGET_TOTAL_MONTHLY_USD` said
  otherwise when the row was created. Change it with `manage.py
  set_total_budget <usd>` (audited; 0 stops every paid call). The narrower
  budgets still apply underneath it. When it is spent, paid rows stop until
  the next month. A purpose whose first row is local keeps working; one
  whose first row is paid is refused, even with a local row behind it. The
  total leaves out only the harness CLI runs (`harness.discovery`,
  `harness.implementation`, `harness.review`), which use other keys and have
  their own caps.
- Because every purpose is now budgeted, **a metered row with neither price
  nor ceiling serves nothing**, and an OpenAI-compatible chat row also needs
  an output cap (§4). Preflight `ai_budgets` WARNs with every purpose no
  active budget covers, which now means someone switched `total_monthly`
  off.
- **The total does not replace the narrower budgets.** The preflight rows
  that ask whether a purpose has its own cap (`voice_budget`,
  `voice_eval_budget`, `learning_budget`, `trust_check`, `proactive_digest`,
  `skills_ai`, `intents_ai`, `flows_ai`) and the `voice_eval` command ignore
  `total_monthly`: they still fail, warn or refuse when the narrower budget
  is missing or switched off. Without it, one purpose could spend the whole
  month and stop chat.
- A window never ends over its limit by a reservation: each metered attempt
  is reserved at its worst case first, concurrent calls included. The one
  exception is a reported or corrected cost above its estimate (§12), graded
  separately by `ai_budget_overrun`.
- Stale reservations: `in_flight` rows older than `AI_STALE_ATTEMPT_MINUTES`
  (20) are closed `lost` by the `ai-close-stale-attempts` beat (every 5 min);
  preflight `ai_in_flight` FAILs past `AI_IN_FLIGHT_ALERT_MINUTES` (60).
- **Image retention:** un-kept images move to the trash after
  `IMAGE_RETENTION_DAYS` (90) — a trash move, restorable — and trashed
  images are purged `TRASH_RETENTION_DAYS` (30) later by the daily
  `media.tasks.retention` beat. Early permanent removal is only a
  `purge_trash` card. Storage cap `IMAGE_STORAGE_MAX_MB` (512 per workspace,
  trash included until purged): new cards are refused `storage_full`;
  Friday never deletes to make room. Count cap `IMAGE_MAX_PER_DAY` (20).
- Voice preferences live until you change or clear them; preview calls are
  ordinary `ModelUsage` rows.

## 9. Postgres connections (`max_connections`)

Every web/worker thread that makes a metered call holds up to **two**
Postgres connections: `default` plus the reservation alias
`ai_reservations` (a copy of `default`'s settings, autocommit, never
migrated). Keep `max_connections` (Postgres default 100) at or above

```text
(web workers × threads + worker concurrency) × 2 + headroom
```

(headroom: migrations, `manage.py` shells, the backup job).
`close_old_connections` recycles the alias like `default`. A metered attempt
is never sent while the alias cannot connect (`reservation_unavailable`,
fail closed for budgeted purposes). `prod.py` refuses
`AI_RESERVATION_DB_ALIAS` empty or `default`.

| Date | Web workers × threads | Worker concurrency | Required | `max_connections` |
|---|---|---|---|---|
| | | | | |

## 10. Preflight rows (Phase 19)

All read-only unless a probe flag says otherwise (§3).

| Row | PASS | WARN / FAIL |
|---|---|---|
| `provider:<row>` | local/fake round trip | cloud row: WARN owner step (not a failure); disabled/keyless WARN |
| `provider_pricing` | every metered row priced or ceilinged, output cap known | FAIL unpriced/uncapped row serving a budgeted purpose (with the §2 table); WARN unbudgeted only, or "verify" placeholder |
| `ai_budgets` | every purpose a metered row could serve is budgeted | WARN with the uncovered purposes |
| `ai_in_flight` | no `in_flight` row older than 60 min | FAIL (the stale-attempt beat is behind) |
| `ai_budget_overrun` | no window over its limit since `AI_BUDGET_OVERRUN_SINCE` | FAIL "reservation"; WARN "correction" (amount shown); WARN while unset or in the future |
| `cost_probe` | (owner, `--cost-probe`) | WARN owner step without the opt-in |
| `routing_chains:config` / `:<purpose>` | chains and hints valid, rows of the right capability | FAIL invalid; `:context` / `:hint` WARN |
| `routing_chains:locality:<row>` | — | FAIL: declared local, host not loopback |
| `routing_chains:cooldown` / `:cache` | — | WARN providers cooling now / LocMem cache |
| `provider_pools` / `:<row>:<slot>` | no pool, or every slot set | WARN unset or cooling ("check the key" after an auth error); FAIL refused name |
| `pool_call:<row>:<slot>` | (owner, `--pool-calls`) | WARN owner step without the opt-in |
| `image_rows` | a usable local image row (cloud rows listed) | WARN owner step (no usable row, or no local one: local-only cards cannot run) |
| `image_budget` | `image` budget active over `image.generate` | FAIL missing or not covering it; WARN inactive |
| `image_beat` | recovery and retention beats scheduled | FAIL missing |
| `image_storage` | fullest workspace under 80 % of the cap | WARN at 80 % and at the cap |
| `image_call:<row>` | (owner, `--image-calls`) | WARN owner step without the opt-in |
| `voice_routes` / `voice_catalogue` | routes and choices name eligible rows | WARN (the route serves meanwhile) |

## 11. Go / no-go (owner)

**Before the month starts:** §2 done; every existing cloud row has a
verified price or ceiling (§4); `AI_BUDGET_OVERRUN_SINCE` is set in
`deploy/docker/.env`.

`AI_BUDGET_OVERRUN_SINCE` (YYYY-MM-DD) is **yours to set**: the day Phase 19
(branch 1b, budget reservations — merged 2026-12-06) was deployed on this
install, never earlier (windows before it predate reservations and would be
graded unfairly). Unset → `ai_budget_overrun` WARNs "not set"; a future
date → WARNs "counting has not started" until it arrives. The row grades
every daily and monthly window of every active budget in the current and
previous calendar month, from that date.

**Over one calendar month:** `ai_budget_overrun` PASS — no window graded
FAIL "reservation", no stale `in_flight` row (a WARN "correction" is
recorded with its amount and reviewed, not a failure by itself) — and
`provider_pricing` PASS (no invisible metered spend). `WARN … owner step`
rows of `make preflight` are not failures; cloud evidence comes from `make
preflight-owner`.

| Month | `AI_BUDGET_OVERRUN_SINCE` | `ai_budget_overrun` line | `provider_pricing` | Corrections reviewed | Result |
|---|---|---|---|---|---|
| | | | | | |

**Fallback exercised:** the chain, pool-rotation, never-to-cloud and
budget-mid-chain suites are green in CI
(`backend/ops/tests/test_providers_media_e2e.py`, plus
`ai_core/tests/test_routing_chains.py`, `test_key_pools.py`,
`test_reservations_db.py`), and one owner drill:

1. Configure a chain for `chat` that starts with your Ollama row (§5).
2. Stop Ollama.
3. A **personal** chat fails closed (no cloud row is called).
4. A **non-personal** chat falls back along its chain.
5. The HUD shows every attempt as its own row (the failing Ollama attempt
   included). Start Ollama again.

| Date | Personal chat | Non-personal chat (served by) | Attempt rows on the HUD |
|---|---|---|---|
| | | | |

Plus §6's image go/no-go (one local image generated, trashed, restored) and
§7's voice record (a second voice picked and previewed).

## 12. Residual risks (ADR-023)

- **A cost above its estimate.** A provider-reported or lookup-corrected
  cost can exceed the ceiling-based reservation, and that one call can push
  a window over its limit; `ai_budget_overrun` grades it WARN "correction"
  with the amount. Keep ceilings honest (§4).
- **Unbudgeted purposes and the reservation alias.** When the alias is
  unavailable and no budget covers the purpose, the attempt row is written
  on `default` inside the caller's transaction; a caller rollback after a
  billed call loses that row (a reporting gap, never a budget bypass). Each
  use logs one content-free warning. Covering the purpose with a budget
  removes the path, so it is unused while `total_monthly` is active.
- **Cooldowns per process without Redis.** The circuit breaker and slot
  cooldowns live in the cache; with LocMem, web and worker each keep their
  own (preflight WARNs).
- **Fixtures, not live shapes.** Chat cost, image and 429 shapes come from
  documentation; until §3's probes are recorded they are unconfirmed. A
  missing or malformed cost field falls back to the configured/ceiling
  price.
- **L2 covers personal calls only.** A non-personal call may still fall
  from a local row to a cloud one along its chain; use
  `AI_LOCAL_ONLY_PURPOSES` for purposes that must never leave this Mac.
- **Compression is sized for the first chain entry**; a smaller later
  window is a preflight WARN only when `AI_MODEL_CONTEXT_WINDOWS_JSON`
  knows both.
- **Keys stay in env** (not the encrypted vault, deferred); pools multiply
  the number of keys in `deploy/docker/.env` — use only your own keys,
  within each provider's terms.
- **Image content is not moderated.** Output checks are format checks
  (type, size, dimensions, truncation), not content checks; the owner
  approves every prompt. A `Bulut dahil` card sends its prompt to the cloud
  row; a chat card is always local.
- **Images live in Postgres.** Storage counts toward database size and
  backups; the cap and retention bound it.
- **More HUD WARNs** after 1a on an install with cloud rows (§1) — expected.

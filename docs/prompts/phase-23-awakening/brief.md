# Phase 23 — Awakening / Uyanış (brief)

Status: written 2026-12-23. The owner accepted `docs/research/2026-12-jarvis-plan.md`
the same day ("Evet, başla"), which records two decisions of its section F:

1. **Brain:** OpenRouter; Claude Haiku 5.5 for daily work, Claude Sonnet 5.6 for
   hard work; at most **10 USD a month**.
2. **Personal data** (calendar, mail, screen text and conversations that read
   them) may go to the cloud, **only after** the no-retention setting is in the
   adapter and verified.

Decisions 3–6 are not taken; no branch here may assume them. Integration branch:
`integ/phase-13` (tip `b48e5ec2`). Every branch, and this brief, needs APPROVE
from an independent Sonnet reviewer before merge.

## Goal
From a Mac that is switched on, one command gives a Friday that answers in
Turkish, knows its owner and shows what it has spent.

**Acceptance (live use, not only tests):** after `make friday` a typed question
gets a real answer; at least five approved memories exist; this month's spend
and limit are on screen. Phase 24 does not start before this.

## Non-goals
No autostart at login (owner: "Şimdilik hayır"). Nothing listens beyond
127.0.0.1. No persona (Phase 24), no multi-tool turns (25), no card-free action,
no cloud speech, no Google link. No model, voice or image download without the owner.

## Baseline (checked against code and the live install, 2026-12-23)
- **No model answers.** `OPENROUTER_API_KEY` is absent. Live chat rows:
  `openrouter` (inactive, `openrouter/auto`, no price, no ceiling), and
  `ollama-local` (**active, tier `cheap`, priority 5, personal data allowed**)
  whose model the owner deleted. `ollama-embedding` is the same case.
- **The dead local row would still win.** Cheap purposes order tier members
  first, so every router call would try Ollama and wait. For a personal call it
  is worse: with a local primary, L2 (`routing.drop_cloud_after_local`) removes
  every cloud row, so the call fails. Adding a key alone does not wake Friday.
- `chat` is in no budget. `budgets_for()` matches a purpose by literal list
  membership (`backend/ai_core/budgets.py`), and the D3 rule "no ceiling, no
  budgeted call" protects only covered purposes: an unpriced row is never refused
  elsewhere.
- `OpenAICompatibleAdapter._request_kwargs` sends model, messages, `max_tokens`
  and `temperature`; `embed()` sends model and input. No routing preference is
  ever sent, so OpenRouter may pick any upstream.
- The `openai` client accepts `extra_body`. `usage.cost` is already read
  (`_reported_chat_cost`); `embed()` does not read it.
- A `GatewayError` in a chat turn becomes one SSE `error` event with
  `error_type`; the web maps it in `tr.chat.streamErrors`.
- The running stack is `compose.yml` + `compose.local-tls.yml`, with the web UI
  as a host process (`next start` on 127.0.0.1:3001). speaches and its three
  models are installed but not running.
- `make up-mac-server` adds `compose.daily.yml` (web UI in a container, same port
  3001) and `compose.home.yml`, which binds `$HOME_BACKUP_HOST_DIR/status` with
  `create_host_path: false`: without that directory it refuses to start.

### OpenRouter facts (public docs and endpoint lists, read 2026-12-23)
- `provider.zdr: true` allows only endpoints on the zero-data-retention list; it
  adds to the account setting and can never loosen it. **It still admits "Safety
  Retention" endpoints** on self-serve accounts. `provider.data_collection:
  "deny"` excludes upstreams that store data non-transiently or may train on it.
- `provider.only: [slug, …]` limits the upstreams.
- `GET /api/v1/endpoints/zdr` (public) lists both `anthropic/claude-haiku-5.5` and
  `anthropic/claude-sonnet-5.6` on `amazon-bedrock` and `google-vertex/global`,
  each with `safety_retention: false`. Anthropic's own endpoint is **not** listed
  for either. `cohere/embed-v4` is listed on Amazon Bedrock (`safety_retention: false`).
- Prices per 1M tokens: Haiku 0.10 / 0.50 USD, but **0.50 / 2.50 USD when the
  prompt has 100,000 tokens or more**; Sonnet 2 / 10 USD; `cohere/embed-v4` 0.12 USD.
- `temperature` is not among the parameters these Haiku endpoints support, so
  `require_parameters: true` could leave no endpoint. Do not send it.
- `GET /api/v1/key` (with the key, free) returns `limit`, `limit_reset`,
  `limit_remaining`, `usage_monthly`. An exhausted key limit answers 402.
- **Not confirmed:** the status code when no endpoint passes the filter, and the
  field that names the upstream in a non-streamed answer. Parse both tolerantly.

## Decisions

**D1 — No retention is enforced per request, in code.** For any row whose
`base_url` host is `openrouter.ai` or a subdomain, chat (sync and stream) and
embedding requests always carry `extra_body.provider = {"zdr": true,
"data_collection": "deny"}`. There is no switch to turn it off. A new row field
`upstream_providers` (JSON list of slugs, default empty) adds `only`; it is
read-only in the admin and changed by an audited command. Brain rows are created
with `["amazon-bedrock", "google-vertex"]`, which also excludes Safety Retention
endpoints as listed today. Other hosts' requests stay byte-for-byte as they are
(tested). The upstream name in an answer, when present, is written to
`context_report["upstream"]` (cleaned, at most 40 characters).

**D2 — Personal data needs D1.** `personal_data_allowed` on an OpenRouter
chat or embedding row counts only while `upstream_providers` is non-empty: the
gateway's eligibility check applies this on every call, and
`set_provider_personal_data --allow` refuses such a row with a reason. Audio and
image rows stay disabled and are outside this phase.

**D3 — One budget over everything.** An `AIBudget` whose `purposes` is `["*"]`
covers every gateway call. One helper decides coverage; `budgets_for`, `spent`
and `pricing_report.budgeted_purposes` all use it. New row `total_monthly`
(default 10 USD, `AI_BUDGET_TOTAL_MONTHLY_USD`), created once by migration and by
`seed_ai_defaults`, never overwritten afterwards. Existing narrower budgets keep
working. Consequences:
- a metered row with neither price nor ceiling now serves nothing (intended);
- calls that cost nothing (local, fake) are never refused;
- harness container runs (`record_external_usage`) use other keys and have their
  own caps: the total does **not** count them, and the screen says so;
- the "unbudgeted" reservation fallback stops applying. A metered call made
  inside a transaction that also creates its workspace or user now fails closed.
  The implementer checks every such call site and records the result.
Tests: every purpose in `AI_PURPOSE_TIERS` and `AI_UNTIERED_PURPOSES`, and one
invented in the test, is refused when the total is spent.

**D4 — Three brain rows.** `setup_brain` creates or updates:

| Row | Model | Tiers | Price in/out | Ceiling in/out |
|---|---|---|---|---|
| `brain-daily` | `anthropic/claude-haiku-5.5` | cheap, mid | 0.10 / 0.50 | 0.50 / 2.50 |
| `brain-strong` | `anthropic/claude-sonnet-5.6` | strong | 2 / 10 | 2 / 10 |
| `brain-embedding` | `cohere/embed-v4` | — | 0.12 | 0.12 |

Output cap 4096 for the chat rows. The ceiling covers the long-prompt price.
Today only `agent.plan` and two Workshop purposes are `strong`; moving hard chat
turns up is Phase 25. The gateway's one fallback stays, so a Haiku outage can use
Sonnet at a higher price: the total budget is the guard, and the attempt row
shows it. The embedding width is read from the first real answer; a mismatch
leaves the row inactive with a clear message. Vectors of different rows never mix
(existing rule); live has none.

**D5 — Dead local rows are switched off, visibly.** `setup_brain` probes active
local chat and embedding rows' `/models` (short timeout, no model call). A row
whose server or model is missing is listed and, after the same typed yes,
deactivated with an audit entry. Nothing is deleted; the command prints how to
turn it back on.

**D6 — The key never leaves the owner's terminal.** `make friday-brain` runs a
stdlib-only host script:
1. refuses without a TTY; reads the key with hidden input; checks only its shape
   (`sk-or-` prefix, printable ASCII, no whitespace);
2. writes `deploy/docker/.env` atomically (temp file in the same folder, mode
   0600, rename), touching only `OPENROUTER_API_KEY`. The key is never an
   argument, never printed, never logged, never in an exception message. An empty
   answer keeps the existing key;
3. recreates only the services that read it, with the compose files of the
   **running** stack (label `com.docker.compose.project.config_files`), so it
   works before and after D8;
4. runs `manage.py setup_brain` in `web`: limit (default 10), the rows, D5, the
   check below, then the trial.
No agent and no CI job runs it with a real key.

**D7 — Verified, then allowed.** `setup_brain`, in this order:
1. reads the public ZDR list; each brain model must be there on an allowed
   upstream with `safety_retention: false`;
2. reads `GET /api/v1/key` and shows the key's own limit; recommends a 10 USD
   monthly limit at OpenRouter as a second guard (not required);
3. asks for a typed `evet`, then makes one small fixed, non-personal call per row
   through the gateway (`ops.preflight`, pinned) and prints answer, upstream and
   cost. This is the owner's approval of the trial call;
4. only if 1 and 3 passed and the upstream, when reported, is an allowed one:
   sets `personal_data_allowed` (audited, reason "owner decision 2026-12-23").
A failed step leaves personal data off and says what is missing. `--check`
repeats step 1 and changes only one thing: a brain model no longer listed loses
`personal_data_allowed`. Preflight gets a row for the stored state (no network).

**D8 — `make friday` / `make friday-stop`.** Host script, no new listener:
1. checks Docker (opens it, waits), disk and memory, in plain Turkish;
2. prepares what `up-mac-server` needs: a private status directory, and
   `HOME_BACKUP_HOST_DIR` only if missing in `.env`;
3. if port 3001 is held by **this repository's** `next start`, stops exactly that
   process; anything else is reported, never killed;
4. runs `make up-mac-server`, waits for health with a deadline;
5. starts speaches on 127.0.0.1:8000 if installed and configured
   (`FRIDAY_START_VOICE=false` skips it: 8 GB Mac), keeping its pid;
6. opens FridayNode if installed; an expired signing profile is a one-line notice;
7. opens the page and prints one summary with a single next step.
Voice and Mac app problems never fail the command; a missing core does.
`friday-stop` stops the containers (never `down -v`, never a volume), speaches by
its recorded pid after checking it is ours, and quits FridayNode.
Running either twice is safe. A second `make friday` with nothing changed must
not rebuild the web UI.

**D9 — Money is visible, silence is explained.** The HUD and chat show "Bu ay
1,24 $ / 10 $" from a read-only endpoint over `total_monthly` (owner only).
When it is spent, chat says that this month's limit is reached, how much it is,
when it resets, and that `make friday-brain` raises it. With no brain row it says
that no brain is connected and names the same command. HUD warns from 80 %.

**D10 — Setup page.** `/kurulum`, owner only: brain, start, voice, Mac app,
Google, briefing. Each shows one state (`hazır`, `eksik`, `sorunlu`) and only the
**first** missing item shows its next step. It reads existing preflight functions
and `core.probes`; no new check logic, no model call, no secret, no host path.

**D11 — "Tanışalım".** About ten fixed questions (address, work, daily rhythm,
likes, quiet hours, people who matter). Each answer becomes an ordinary memory
proposal through the existing service; the owner approves each. Every question
can be skipped; no model call is needed. Quiet hours go to the existing proactive
setting only on the owner's own confirmation.

**D12 — Signing.** The spike answers: can FridayNode run with a stable identity
without a keychain access group and so without a 7-day profile? It works on a
separate test bundle id. If the key's storage changes, ADR-013 gets an amendment
before the feature branch. If it fails, stop: the owner chooses between the paid
account and regular rebuilds (decision 5).

**D13 — The Mac's own model.** A small Swift helper on 127.0.0.1 with a random
token, OpenAI-compatible chat only, a new **local** row with its own provider
name, inactive by default. A refusal is an adapter error, never an answer.
Non-personal calls may fall back to the cloud row; personal ones do not (L2). It
serves only purposes an ADR-023 amendment lists after measuring; it never becomes
the primary for `chat`.

## Branches

| # | Branch | Decisions | After |
|---|---|---|---|
| 1 | `feat/p23-brain-gateway` | D1, D2, D3; ADR-023 and ADR-010 amendments | — |
| 2 | `feat/p23-brain-setup` | D4–D7, D9; runbook `docs/runbooks/friday-start.md` part 1 | 1 |
| 3 | `feat/p23-start` | D8; runbook part 2 | — |
| 4 | `spike/p23-node-signing`, `feat/p23-node-signing` | D12 | — |
| 5 | `feat/p23-setup-page` | D10 | 2, 3 |
| 6 | `feat/p23-intro` | D11 | 2 |
| 7 | `feat/p23-apple-local` | D13 | 2 |
| 8 | `chore/p23-closeout` | live acceptance, docs | all |

Branch 1 of the plan (`feat/p23-brain-setup`) is split in two so the gateway
change is reviewed alone. 1 and 3 can run at the same time; both edit neither the
same module nor the same docs file. Friday is usable after branches 2 and 3.

## Tests (beyond the usual gates)
- Real adapter over `httpx.MockTransport`: the exact `provider` object on sync,
  stream and embed; unchanged bodies for other hosts; look-alike hosts
  (`openrouter.ai.example.com`) are not treated as OpenRouter.
- A 404 or 402 from OpenRouter is a safe, non-retryable error.
- Personal call × OpenRouter row with an empty upstream list → fails closed.
- Total budget: entry check, reservation, two concurrent calls, streaming, embeddings.
- Host scripts under a temporary HOME and fake `docker`/`open`/`lsof`: no key in
  output, arguments or errors; `.env` other lines untouched; interrupted write
  leaves the old file; foreign process on 3001 survives; no volume flag is ever passed.
- Role × endpoint tests for every new endpoint.

## Owner steps
1. Create an OpenRouter account and key (their sign-in, their payment); optionally
   a 10 USD monthly limit on the key.
2. `make friday-brain`: paste the key into the terminal, never into chat; type
   `evet` for the trial.
3. `make friday`, then "Tanışalım".

## Risks
| Risk | Answer |
|---|---|
| OpenRouter's list changes later | requests always carry `zdr` and `only`: no match means an error, not a leak; `--check` and the preflight row show it |
| "No retention" is the vendor's promise | said plainly in the runbook; private memories, screenshots and audio never go |
| Embeddings send approved memory text to a second model vendor's model | hosted on Amazon Bedrock under the same rule; named in the consent text |
| Turkish text costs more tokens than characters / 4 | the reservation uses ceilings, and the reported cost replaces the estimate |
| First `make friday` build is slow on 8 GB | says so before it starts; later runs reuse images |

## Rollback
Brain: `set_provider_personal_data brain-daily --deny --deactivate` (and the other
rows), or empty `OPENROUTER_API_KEY`. Budget: the `total_monthly` row's active flag.
Start: `make friday-stop`, then `make up-local-tls` as before.

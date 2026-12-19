# Friday v2 plan — automations, integrations, channels and a learning agent

Status: **Proposed** (written 2026-12-04, on the owner's request of the
same day: "n8n'in sunduğu her şeyi, OpenClaw ve Hermes Agent'ın tüm
özelliklerini istiyorum; araştır, v2 planı çıkar, sonra implemente et").
Inputs: feature inventories of n8n 3.4, OpenClaw 2026.12.x and Hermes Agent
(December 2026, summarised in §B with sources), the current Friday
inventory (`integ/phase-13`), CLAUDE.md, ADR-001..018, the Friday 3.0
roadmap (`2026-11-roadmap-proposal.md`) and MASTER_PLAN "Friday 3.0 phases".

## Yönetici özeti (Türkçe)

- **Hedef:** n8n'in otomasyon gücü, OpenClaw'un "her kanaldan ulaşılan
  kişisel asistan" deneyimi ve Hermes'in "deneyimden öğrenen ajan" döngüsü
  Friday'de — ama Friday'in kuralları bozulmadan: tek AI kapısı ve her
  çağrıda ModelUsage, onay kapısı, workspace izolasyonu, Postgres asıl
  kaynak, her şey yerel ve yalnızca 127.0.0.1.
- **Kopyalamıyoruz, fikirleri yeniden yazıyoruz.** n8n'in kodu Sustainable
  Use License altında (açık kaynak değil); kodunu almak depoya lisans
  yükümlülüğü taşır. OpenClaw ve Hermes MIT ama kendi LLM çağrıları,
  hafızaları ve onay sistemleri var; 3.0 planında da kabul edildiği gibi
  bağımlılık olarak alınmıyor. Her özellik Friday'in kendi tasarımıyla
  ("clean-room") yazılır.
- **"3.000 entegrasyonun hepsi" gerçekçi değil, ama erişim mümkün:** üç
  katman. (1) **Yerleşik bağlayıcılar**: en çok kullanılan ~25 servis
  Friday'in kendi kodu olarak (Google, GitHub, Notion, Todoist, Spotify,
  RSS, hava durumu, Slack/Discord…). (2) **Bildirimsel HTTP bağlayıcısı**:
  bir REST API'yi kod yazmadan, sahibin onayladığı bir manifestle eklemek
  (n8n'deki "HTTP Request + credential"). (3) **Köprüler**: yerel n8n
  (zaten var, iş akışı başına izin listesi) ve sahibin onayladığı MCP
  sunucuları. Böylece n8n'in kataloğundaki her şeye Friday üzerinden
  ulaşılabilir, ama her biri izin listesinden geçer.
- **Yeni çekirdek: "Akışlar" (Flows, Phase 14).** n8n'in iş akışı modeli
  Friday'e uyarlanıyor: tetikleyici (zamanlama, gelen webhook, uygulama
  olayı, el ile, sesle önerilen) → adımlar (okuma aracı, LLM adımı,
  dönüştürme, koşul, döngü, alt akış, **onay bekle**, yazma aracı) →
  çalıştırma geçmişi, yeniden deneme, hata akışı. **Kritik kural:** bugün
  zamanlanmış çalışmalar hiçbir şey okuyamaz/yazamaz (ADR-016). Yeni
  **ADR-019** bunu şöyle açar: sahibin web'de **sürüm sürüm onayladığı**
  bir akış, yalnızca o sürümde adı geçen okuma araçlarını gözetimsiz
  çalıştırabilir; **yazma/gönderme/silme her zaman bir onay kartı**
  olarak bekler, asla kendiliğinden çalışmaz. Akış yazabilen tek kişi
  sahiptir; Friday akış önerebilir, kuramaz ("cron cron yaratamaz" kuralı
  korunur).
- **Kanallar (Phase 16):** Telegram zaten var; Discord, Slack, Signal,
  e-posta (IMAP/SMTP), ntfy bildirimleri eklenir. Hepsi **dışarıya port
  açmadan** çalışır (uzun-yoklama / soket modu). Bilinmeyen gönderen
  eşleştirme koduyla eklenir (OpenClaw/Hermes modeli); bu kanallar düşük
  güvenli: okuyabilir, öneri oluşturabilir, onaylayamaz.
- **Ajan yetenekleri (Phase 17):** sandbox içinde tarayıcı (Playwright;
  form doldurma/gönderme onaylı), web arama + sayfa okuma, geçmiş
  konuşmalarda arama, alt ajanlar (görev paylaştırma), ağsız kod
  çalıştırma sandbox'ı, Friday'i Claude Code'a **MCP sunucusu** olarak
  açmak (görevlerin, hafızan, onayların — salt okunur + öneri).
- **Öğrenme döngüsü v2 (Phase 18):** Hermes'teki gibi Friday tekrar eden
  işlerden **kendi skill önerilerini** çıkarır, kullandıkça düzeltme
  önerir, "/öğren <URL>" ile bir dokümandan skill üretir; hepsi sahibin
  onayıyla. Dışarıdan skill içe alma yalnızca dosyadan ve statik
  tarayıcıdan geçerek (ClawHub'daki yüzlerce zararlı skill olayı nedeniyle
  otomatik pazar yeri yok). "Durumsal niyetler" (bir olay olunca
  hatırlat/öner) eklenir.
- **Sağlayıcılar ve medya (Phase 19):** gateway'de sağlayıcı yedekleme
  zinciri, anahtar havuzu, maliyet/kalite yönlendirmesi; görsel üretimi ve
  ek TTS sağlayıcıları — hepsi ModelUsage ve bütçe altında.
- **Sıra ve ilk iş:** 14 (Akışlar) → 15 (Bağlayıcı SDK + katalog) → 16
  (Kanallar) → 17 (Ajan araçları) → 18 (Öğrenme v2) → 19 (Sağlayıcılar).
  Sahip yokken yapılabilecek ilk iş Phase 14'ün çekirdeği: hiçbir hesap
  veya şifre gerektirmiyor. Kimlik bilgisi isteyen her bağlayıcı kodu
  sahte sunucularla test edilerek yazılır; gerçek hesapla deneme sahibin
  adımıdır.

## A. Non-negotiables carried into v2

Every v2 phase keeps CLAUDE.md's nine rules. In particular:

1. **One gateway door.** A Flow's LLM step, a browser agent's reasoning, a
   skill proposal — all go through `ai_core.InferenceGateway` with a
   `ModelUsage` row, a purpose and a budget.
2. **Approval gate.** Writes, deletes, deploys and external sends (an
   email, a Slack message, a form submit) create an `ApprovalRequest`. No
   v2 feature auto-approves: Hermes' "smart" LLM-rated approval mode and
   OpenClaw's elevated exec are **explicitly rejected**. The ADR-018
   direct media class stays the single exception.
3. **Workspace scoping.** Flows, credentials, channels and skills carry
   `workspace_id`; every queryset goes through `for_actor()`.
4. **Local-only for now.** Everything binds to loopback. Channels use
   outbound connections only (long polling, Socket Mode, the Discord
   gateway, IMAP). Inbound webhooks are loopback endpoints; exposing one to
   the internet is a later, owner-decided step (VPS plan).
5. **No third-party agent runtimes as dependencies.** n8n is a governed
   sidecar (already), not a runtime Friday's logic depends on. OpenClaw
   and Hermes are idea sources only.
6. **Supply chain.** No marketplace auto-install. Skills, MCP servers and
   connector manifests enter only through the allowlist + manifest
   process (`docs/security/mcp-governance.md`), after a static scan, with
   per-version owner approval.

## B. What the three references offer (inventory, December 2026)

**n8n 3.4** (Sustainable Use License; ~213k stars) — a workflow engine:
canvas of nodes passing `{json, binary}` items; expressions; triggers
(manual, webhook, form, chat, schedule, polling app triggers, error
trigger, sub-workflow, MCP server trigger, message queues); flow nodes (if,
switch, merge, filter, loop, wait, aggregate, dedupe, sort, limit, code,
HTTP request); queue mode with workers; per-node retries and on-error
policies; error workflows; pinned test data; execution history with
pruning; encrypted credentials (OAuth2, API key, header, basic); variables;
git-backed environments; 9,000+ templates; ~330 node packages / ~3,000
catalogue entries (Gmail, Slack, Telegram, Discord, Google Workspace,
Microsoft 365, GitHub/GitLab, Notion, Airtable, Postgres, Stripe, Home
Assistant, Spotify, OpenAI/Anthropic/Ollama …); AI agent cluster nodes
(models, memory, tools, vector stores, MCP client and server, evaluations,
guardrails, budgets); human-in-the-loop (wait-for-approval, "send and wait"
in channel nodes, per-tool approval); data tables; RBAC and audit.
Sources: github.com/n8n-io/n8n, docs.n8n.io (release notes, queue mode,
HITL), n8n.io/integrations, LICENSE.md.

**OpenClaw 2026.12** (MIT) — a gateway-centred personal assistant: one
local gateway serving 20+ chat channels (WhatsApp, Telegram, Slack,
Discord, Signal, iMessage, Matrix, Teams, Google Chat …) with DM pairing
codes and allowlists; nodes on macOS/iOS/Android/watchOS/headless (camera,
screen, location, `system.run` allowlist, wake word, talk mode,
notifications, SMS); a tool catalogue (exec, files, browser, web search and
fetch, cross-channel message, sessions and sub-agents, goals, automations
(cron), webhooks `/hooks/<name>`, Gmail Pub/Sub trigger, image/music/video
generation, TTS, canvas widgets, tool search); policy allow/deny per agent
and channel; SKILL.md skills with gating metadata and the ClawHub registry;
plugins (channel, provider, tool); MCP client registry with OAuth and an
MCP server mode exposing conversations to Claude Code/Codex; Markdown
memory (`USER.md`, `MEMORY.md`, daily notes, "dreaming" consolidation,
hybrid search); standing orders and standing intents; `security audit`.
Known incidents: hundreds of malicious ClawHub skills (AMOS stealer), 30k+
internet-exposed instances. Sources: docs.openclaw.ai (nodes, tools,
skills, memory, gateway/security, cli/mcp, automation/gmail-pubsub);
Unit 42, The Hacker News, Dark Reading reports.

**Hermes Agent** (MIT, Nous Research) — a self-improving agent: skills
created and patched from experience (`skill_manage`), background review
after turns, write approval for memory and skills, `/learn` from a URL or
directory, `/journey` timeline; agentskills.io SKILL.md with progressive
disclosure; bounded `MEMORY.md`/`USER.md` + SQLite FTS5 session search +
external memory providers (Honcho …); checkpoints and `/rollback`; tools
(terminal backends local/Docker/SSH/Modal/Daytona, `execute_code` with
tool RPC, `delegate_task` sub-agents, browser, web search, vision, image
generation, TTS, cron in natural language); a messaging gateway for 20+
platforms with default-deny pairing and approver lists; CLI/TUI, ACP IDE
adapter, OpenAI-compatible server; provider routing, fallback chains and
credential pools; voice mode with wake word; batch trajectories and
Atropos RL environments; importers from OpenClaw/Claude Code/Codex;
approval modes (manual/smart/off), hardline blocklist, container
isolation. Sources: github.com/NousResearch/hermes-agent,
hermes-agent.nousresearch.com/docs (skills, memory, messaging, security,
voice, environments).

## C. Gap analysis

Legend: **have** = shipped on `integ/phase-13`; **partial**; **gap**;
**reject** = deliberately not adopted (reason given).

| Capability | n8n | OpenClaw | Hermes | Friday today | v2 |
|---|---|---|---|---|---|
| Workflow engine (trigger → steps → history) | core | cron + hooks | cron | **gap** (fixed proactive kinds only) | P14 |
| Schedule triggers by owner | yes | yes | NL cron | partial (2 kinds) | P14 |
| Inbound webhooks | yes | `/hooks/*` | yes | **gap** | P14 |
| App-event triggers (new mail, new issue) | yes | Gmail Pub/Sub | — | gap (calendar ingestion only) | P14 + P15 |
| Wait for approval mid-flow | yes | — | approve/deny | have (approval gate), not in flows | P14 |
| Retries, error workflow, run history | yes | — | — | gap | P14 |
| Expressions / data transforms | yes (JS) | — | `execute_code` | gap | P14 (safe subset, no code) |
| Code step | JS/Python | exec | `execute_code` | harness Docker only | P17 (sandbox) |
| Encrypted credential store | yes | secrets | `.env` | partial (env + connector bindings) | P15 |
| OAuth2 helper | yes | MCP OAuth | — | gap | P15 |
| Generic HTTP connector | yes | `web_fetch` | — | gap | P15 |
| Native integrations | ~330 | via skills | via skills | Google, GitHub, HA, n8n | P15 (+~25) |
| MCP client registry | yes | yes | yes | have (governed, pinned) | P15 UI |
| Friday as MCP server | MCP trigger | `mcp serve` | — | gap | P17 |
| Chat channels | send nodes | 20+ | 20+ | Telegram, web, voice | P16 (+5) |
| DM pairing + allowlists | — | yes | yes | Telegram link codes | P16 |
| Cross-channel send | — | `message` | yes | gap | P16 (gated) |
| Browser automation | Browser Use | yes | yes | **gap** | P17 |
| Web search / fetch | HTTP | yes | yes | knowledge URL fetch | P17 |
| Session search | — | memory_search | FTS5 | gap | P17 |
| Sub-agents / delegation | agent tools | yes | yes | harness only | P17 |
| Checkpoints / rollback | — | — | yes | trash + harness branches | P17 (files written by Friday) |
| Skills (SKILL.md) | agent skills | yes | yes | have (per-version approval, curator) | P18 |
| Self-created skills from experience | — | — | yes | partial (playbooks from harness) | P18 |
| Skill import + scan | — | ClawHub | hub + scanner | gap | P18 (file import only) |
| Memory: profile + facts + graph | memory nodes | Markdown | MEMORY/USER | have (blocks, graph, RRF) | keep |
| Dreaming / reflection | — | yes | background review | have (nightly + weekly) | keep |
| Standing intents | — | yes | — | gap | P18 |
| Provider fallback / pools / routing | model selector | failover | yes | partial (tiers, budgets) | P19 |
| Image / music / video generation | vendor nodes | yes | FAL | gap | P19 (image only) |
| Voice, wake word, talk mode | — | yes | yes | have (server side) | keep |
| Nodes (Mac/Linux) | — | yes | — | have (protocol v2) | keep |
| Camera/screen/location from phone node | — | yes | — | gap | backlog (iOS) |
| Smart LLM-rated auto-approval | — | — | yes | — | **reject** (ADR-004) |
| Skill marketplace auto-install | — | ClawHub | hub | — | **reject** (supply chain) |
| WhatsApp (unofficial libraries) | Cloud API | Baileys | yes | — | **reject for now** (ToS, ban risk); Cloud API later |
| RL / trajectory generation | — | — | Atropos | — | **reject** (not a personal-assistant need) |
| Community node / package auto-install | community nodes | plugins | plugins | — | **reject** (supply chain; reviewed manifests only) |
| Host exec / elevated exec (`system.run`) | Execute Command | yes | terminal | node `repo.command.run` allowlist | **reject** beyond the ADR-014 allowlist |
| Hosted multi-user deployment | cloud | — | — | — | out of scope (personal-first) |

## D. Phases

Numbering continues after 13b; Phase 7 (Workshop) stays in the backlog
(scheduled by the owner on 2026-12-12, see §G).
Each phase ends in a go/no-go checkpoint like the 3.0 phases. Branches
follow `feat/pN-<topic>`; every branch gets an independent Sonnet review
before merging into the integration branch `integ/phase-13` (renamed only
by the owner).

### Phase 14 — Flows (the automation engine)

New kernel app `flows` (no `apps.modules` import; may import `tools`,
`approvals`, `ai_core`, `audit`, `core`). Brief:
`docs/prompts/phase-14-flows/brief.md`. ADR-019 "Owner-approved flows"
amends ADR-016 D2.

- **Model.** `Flow` (workspace, name, enabled) → `FlowVersion` (immutable
  JSON definition, sha256, status `draft|approved|retired`, approved_by,
  approved_at) → `FlowRun` (version, trigger, status, started/finished,
  error code) → `FlowStepRun` (step id, status, attempt, bounded
  output, `ModelUsage` id, `ApprovalRequest` id).
- **Definition (JSON, validated by a strict schema).** `trigger` + ordered
  `steps`, each `{id, kind, ...}`. Step kinds: `read` (a registered read
  tool + arguments), `llm` (a prompt template + purpose, through the
  gateway), `transform` (set/pick/rename/template fields — a closed,
  side-effect-free expression language, no `eval`), `condition`
  (if/else on a typed comparison), `foreach` (bounded loop), `wait`
  (duration), `approval` (propose a gated tool with arguments; the run
  pauses until the owner decides; rejection ends the branch), `notify`
  (branch 1: recorded on the run; branch 3: also a Friday notice through
  a registered bridge), `subflow` (another approved flow, depth ≤ 3).
- **Triggers.** `manual` (web button, or a chat/voice proposal the owner
  confirms), `schedule` (cron expression or interval, owner-made only),
  `webhook` (loopback `POST /api/flows/hooks/<id>` with a per-flow secret
  and HMAC), `event` (an internal event: a new notice, a task due, a
  connector poll delta — P15 adds app events).
- **ADR-019 rules** (revised after review: argument scope/destination
  pinning, card caps, a `flow` channel, the context opened inside the run
  task, audit correlation by run id). Only an *approved* version runs
  unattended. Approval is
  per-version in the web UI by the owner (like SKILL.md versions); any
  edit makes a new draft. An unattended run may execute exactly the read
  tools and LLM purposes listed in its approved version (an allowlist
  computed at approval and stored with the version); every other effect
  stays denied by the existing guard. Write steps always produce an
  `ApprovalRequest` (origin `flow`, requested channel web) and pause.
  Flows cannot create, edit or approve flows, schedules or skills
  ("cron cannot create cron"). Per-flow and global budgets
  (runs/day, LLM tokens/day, steps/run, wall time).
- **Execution.** Celery task per run; step-level retries with backoff;
  an optional error flow; idempotent resume after a worker crash (the
  step-run row is the checkpoint); bounded outputs (size cap, scrubbed);
  run history with retention.
- **UI.** `/flows` list, a flow page with the definition (form-based
  editor + JSON view; a canvas is a later polish), versions with
  approve/retire, runs with per-step detail, a "test run" with pinned
  sample input that never touches gated tools.
- **Assistant.** "Her sabah 9'da GitHub'daki açık PR'larımı özetle" →
  the router drafts a flow definition (a proposal card, never saved as
  approved); the owner reviews and approves on `/flows`.
- **Branches.** (1) `feat/p14-flows-core` — app, models, schema,
  validator, engine for manual runs with read/transform/condition/
  foreach/notify steps, API, tests; (2) `feat/p14-flows-approval` —
  ADR-019, per-version approval, the unattended allowlist hook,
  `approval` and `llm` steps, budgets; (3) `feat/p14-flows-triggers` —
  schedule, webhook, internal events, retries, error flow, retention;
  (4) `feat/p14-flows-ui` — `/flows` pages; (5) `feat/p14-flow-drafts` —
  the assistant drafting flows; (6) `chore/p14-closeout` — preflight
  rows, e2e, runbook `flows.md`.
- **Go/no-go.** Owner runs ≥ 3 real flows for two weeks; zero effects
  outside the approved allowlist in the audit; every write went through a
  card.

### Phase 15 — Connector SDK and catalogue

- **Credential vault**: `connectors.Credential` (workspace-scoped, values
  encrypted at rest with a key from env (`FRIDAY_CREDENTIAL_KEY`), never
  returned by the API, never in prompts, redacted in logs); OAuth2
  authorization-code helper with a loopback redirect and refresh.
- **Declarative HTTP connector**: a manifest (base URL allowlist, auth
  scheme, operations with method/path/strict argument schema/response
  projection, data class, read vs gated write) authored as code-reviewed
  files, so a new REST API is a reviewed manifest rather than new Python.
  SSRF guard (no private ranges except allowlisted loopback services).
- **Catalogue wave 1** (each = manifest + governance doc + allowlist row +
  fake-server tests): Gmail (labels, threads, drafts; send gated), Google
  Calendar (existing, extended), Google Drive/Sheets/Docs, GitHub
  (issues, PRs, notifications), Notion, Todoist, Linear, RSS/Atom,
  Open-Meteo weather, Spotify (playback control is direct-media-like →
  gated by default), Home Assistant events, Slack/Discord (read + gated
  post), Dropbox, Hacker News, Wikipedia, ntfy.
- **App-event triggers** for flows via polling with delta baselines.
- **UI**: `/connectors` gains credentials and the HTTP-manifest list.
- Go/no-go: five catalogue connectors used by real flows.

### Phase 16 — Channels

- A `channels` kernel layer generalising `integrations/telegram`: one
  inbound pipeline (pairing, allowlist, rate limit, low-trust channel
  constant, scrubbed audit) and an outbound `message.send` gated tool.
- Adapters, all outbound-only: Telegram long polling (no public webhook),
  Discord gateway bot, Slack Socket Mode, Signal via a local
  `signal-cli` daemon, email (IMAP IDLE/poll + SMTP; send gated), ntfy
  (push notifications to the phone; notices only).
- Pairing: unknown senders get an 8-character code that expires in an
  hour, approved by the owner on `/integrations`; lockout after 5
  failures. Channel turns may read and propose, never approve (ADR-015
  style), and never carry personal data unless the channel is marked
  personal by the owner.
- Go/no-go: two weeks of daily use on two channels with zero unpaired
  turns answered.

### Phase 17 — Agent tools

- **Browser**: a Playwright sidecar container (no host network, an egress
  proxy with an owner allowlist, SSRF guard); read tools `browser.read`
  (render + extract) and `browser.screenshot`; gated `browser.act`
  (click/fill/submit) with a per-step card summary.
- **Web search and fetch**: a provider-agnostic `web.search` read tool
  (SearXNG sidecar locally, or a keyed API through the credential vault)
  and `web.fetch` with readability extraction; results fenced as
  untrusted.
- **Session search**: Postgres full-text search over the owner's own
  conversations and voice turns, workspace-scoped, as a read tool and a
  `/chat` search box.
- **Sub-agents**: `agents.delegate` — a bounded child run (own context,
  read tools only, budget, depth 1) whose result returns as a follow-up.
- **Code sandbox**: `code.run` — Python in a network-less container with
  CPU/memory/time limits, reading only flow-provided input; gated for
  the first version.
- **Friday as an MCP server**: a stdio/HTTP MCP endpoint on loopback for
  Claude Code/Codex, authenticated by a PAT, exposing read tools (tasks,
  memory search, notices, approvals list) and proposal tools (draft a
  task, propose an approval) — never decide.
- Go/no-go: browser and web tools used in real flows; zero sandbox
  escapes in the escape suite.

### Phase 18 — Learning loop v2

- **Skill proposals from experience**: after a multi-step chat or flow
  run, a background review (gateway, budget, `skills.propose` purpose)
  may propose a new SKILL.md or a patch to an existing one; the owner
  approves per version (the existing skills path). Note (Phase 18
  brief D3): v1 learns from chats only; flow runs as experience are
  deferred, because `flows` and `skills` may not import each other
  (Phase 14 D1 / Phase 12 D19 contracts) and an approved flow is already
  an owner-reviewed procedure.
- **`/öğren <URL|dosya>`**: build a knowledge skill (index + references)
  from a document; the fetch goes through `web.fetch`.
- **Skill import**: from a local file or zip only; a static scanner
  (exfiltration, destructive commands, invisible Unicode, prompt
  injection markers, oversized files) blocks dangerous verdicts with no
  override; the owner approves the rest.
- **Standing intents**: "PR'ım merge olunca haber ver" → an event-scoped
  intent stored with a TTL, firing a notice (no effects).
- **Journey**: a timeline of learned skills, memories and intents with
  edit/forget.
- Go/no-go: ≥ 50 % of skill proposals accepted over two weeks.

### Phase 19 — Providers and media

- Gateway fallback chains per purpose (primary → secondary), credential
  pools rotating on 429, routing by cost/latency/quality hints — every
  attempt its own `ModelUsage` row (existing rule).
- `image.generate` (OpenRouter or a local model) as a gated tool with a
  monthly budget; extra TTS voices.
- Go/no-go: no budget overrun in a month; fallback exercised in tests.

## E. Risks

- **Scope.** n8n is a company-sized product. v2 targets the parts a
  single owner uses; the catalogue grows connector by connector, each
  reviewed.
- **Unattended reads** (ADR-019) widen ADR-016. Mitigations: per-version
  approval, a stored allowlist, budgets, full audit, writes still carded.
- **Untrusted content** (web pages, emails, chat messages) is the main
  prompt-injection vector: always fenced, never instructions, never
  enough to approve anything.
- **Credentials** at rest: encrypted with an env key; the key never
  enters the database or the repo; rotation documented.
- **Licensing**: no n8n source is copied; manifests and node concepts are
  re-designed. MIT ideas from OpenClaw/Hermes are re-implemented.

## F. Owner decisions (recommended answers; the owner may override)

| # | Decision | Recommended |
|---|---|---|
| v2-d1 | Unattended reads for owner-approved flow versions (ADR-019) | Yes, read tools listed in the approved version only; writes always carded |
| v2-d2 | Flow definitions: a safe expression subset instead of JS/Python code | Yes; code only via the P17 sandbox, gated |
| v2-d3 | Channels outbound-only (no public webhooks) while Friday is local | Yes |
| v2-d4 | WhatsApp | Not now (unofficial libraries risk bans); revisit with the Cloud API on the VPS |
| v2-d5 | Skill marketplace | No auto-install; local file import with scanner + approval |
| v2-d6 | Web search provider | SearXNG sidecar locally first |
| v2-d7 | Credential key | `FRIDAY_CREDENTIAL_KEY` in env, backed up with the age key, never in Postgres |

Until the owner says otherwise, implementation follows the recommended
answers; ADR-019 stays **Proposed** and every unattended read is visible
on the audit view.

## G. Implementation status

- 2026-12-04: this plan written (branch `docs/v2-plan`). Phase 14 brief
  and ADR-019 (Proposed) added with it; revised after an independent
  review (REVISE, 15 points: ADR-019 decisions 3-10, brief D3-D9, two
  more rejects, the ADR-016 amendment note). Next: `feat/p14-flows-core`.
- 2026-12-04: **Phase 14 (Flows) complete** on `integ/phase-13`: core,
  approval + unattended allowlist, llm/approval steps, schedule and
  webhook triggers, `/flows` UI, assistant drafts, closeout, trash + HUD.
  Deferred: internal-event triggers, step retries, error flow, subflows.
- 2026-12-04: **Phase 15 (Connector SDK and catalogue) complete** on
  `integ/phase-13`: flow reads, credential vault, declarative HTTP bridge
  (SSRF guard, gated POST writes, literal GET headers, named reducers),
  catalogue weather, Hacker News, Wikipedia, RSS/Atom feeds, ntfy,
  Todoist, Notion; closeout (keyed-flow e2e, `connectors_keyed`
  preflight row). Deferred (brief D6): app-event polling triggers, OAuth2
  helper, HTTP connectors in company workspaces, the rest of catalogue
  wave 1 (Drive/Sheets/Docs, Linear, Spotify, Slack/Discord, Dropbox).
  Next: Phase 16 (channels).
- 2026-12-05: **Phase 16 (Channels) complete** on `integ/phase-13`
  (ADR-020): channels core (pairing, one inbound pipeline, empty-context
  non-personal turns), Telegram long polling, Discord gateway and Slack
  Socket Mode, Signal via a `signal-cli` sidecar, email (IMAP poll + SMTP
  replies, owner-initiated pairing), the gated `channel_send`; closeout
  (channels e2e, runbook with owner steps and preflight rows). Deferred:
  WhatsApp, group chats, attachments, Matrix/IRC, channel reads, IMAP IDLE,
  email `channel_send`, live checks against real Discord/Slack/Signal/mail.
  Next: Phase 17 (agent tools).
- 2026-12-05: Phase 17 brief written
  (`docs/prompts/phase-17-agent-tools/brief.md`, branch `docs/p17-brief`),
  revised after an independent review: session search, SearXNG web search,
  guarded web fetch with a URL-provenance rule, a Playwright browser behind
  an allowlisting egress proxy, gated `browser_act`, a bounded
  `agent_delegate`, a gated network-less `code_run`, Friday as a loopback
  MCP server (read + propose, `mcp` PAT kind); ADR-021 (Proposed) lands
  with the web branch. Next: `feat/p17-session-search`.
- 2026-12-05: **Phase 17 (Agent tools) complete** on `integ/phase-13`
  (ADR-021): session search, SearXNG web search, guarded web fetch with
  URL provenance, browser read/screenshot behind an allowlisting egress
  proxy, gated `browser_act`, bounded `agent_delegate`, gated network-less
  `code_run`, Friday as a loopback MCP server (read + propose); closeout
  (agent-tools e2e, sandbox escape and browser egress live suites behind
  their profile markers, runbook `docs/runbooks/agent-tools.md` with owner
  steps, memory budget and preflight rows). Deferred: keyed search APIs,
  screenshot vision, logged-in browsing, unattended `browser_act` /
  `code_run`, sandbox packages, MCP stdio/SSE/resources and company
  workspaces, delegates from channels and depth > 1, semantic session
  search; live runs against the real sidecars are the owner's go/no-go.
  Next: Phase 18.
- 2026-12-05: Phase 18 brief written
  (`docs/prompts/phase-18-learning-v2/brief.md`, branch `docs/p18-brief`):
  a static skill scanner with no override on every proposal path (the
  file/zip upload already existed), skill proposals from chat experience
  (`skills.propose`), `/öğren` knowledge skills through `web_fetch` with
  untrusted references, a `core.events` registry, notice-only standing
  intents, the `/journey` timeline; ADR-022 (Proposed) lands with the
  scanner branch. Next: `feat/p18-skill-scanner`.
- 2026-12-06: **Phase 18 (Learning loop v2) complete** on
  `integ/phase-13` (ADR-022): a static skill scanner with no override on
  every proposal path, skill proposals from chat experience
  (`skills.propose`), `/öğren` and "Dosyadan öğren" knowledge skills whose
  references stay untrusted data (never attachable to a harness job), the
  `core.events` registry with five v1 kinds, notice-only one-shot standing
  intents delivered through the heartbeat, the `/journey` timeline with
  reversible forget/restore; closeout (learning-v2 e2e, scanner corpus,
  preflight `skills_learning` go/no-go share and `events_registry`, runbook
  `docs/runbooks/learning-v2.md`). Deferred: flow runs and channel/voice
  chats as experience, company-workspace learning, PDF/HTML learning,
  connector events (PR merge) and "went offline" for intents, repeating
  intents and intents with effects, flow event triggers, semantic proposal
  dedup, Journey export; the two-week go/no-go is the owner's. Next:
  Phase 19.
- 2026-12-06: Phase 19 brief written
  (`docs/prompts/phase-19-providers-media/brief.md`, branch
  `docs/p19-brief`): one `ModelUsage` row per provider attempt (the
  ADR-003 2026-11-20 amendment, never implemented: the gateway writes one
  row per call), honest cloud pricing, worst-case estimates and
  priced-attempt reservations so budgets hold across fallbacks, a
  locality field with a never-fall-back-to-cloud rule for personal-data
  and local-only calls, per-purpose chains, cost/latency/quality hints,
  cooldowns, env-only key pools rotating on 429, `image.generate` as the
  gated `media.image_generate` tool (local first, monthly `image` budget,
  Postgres storage, ADR-009 trash/retention), owner-chosen TTS voices;
  ADR-023 (Proposed) lands with branch 1a; revised after an independent
  review (REVISE: 7 major, 9 minor). Next: `feat/p19-attempt-rows`.
- 2026-12-10: **Phase 19 (Providers and media) complete** on
  `integ/phase-13` (ADR-023, Proposed until the owner's review): 1a
  `feat/p19-attempt-rows` (merge `1601b417`: one `ModelUsage` row per
  provider attempt under a `call_id` -- the ADR-003 2026-11-20 amendment,
  now implemented -- locality with a loopback re-check, the test-suite
  network guard and owner-opt-in cloud preflight), 1b
  `feat/p19-budget-reservations` (`e7f619bc`: metered rows, ceilings,
  effective output caps, worst-case reservations on their own connection so
  no window ends over its limit, `--fill-ceilings`, `--cost-probe`), 2
  `feat/p19-routing-chains` (`0e1e29e9`: per-purpose chains,
  cost/latency/quality hints, cooldowns, L2 never local -> cloud for
  personal calls, L3 local-only purposes), 3 `feat/p19-key-pools`
  (`5fa8794a`: env-only key pools rotating on 429 without the backoff
  sleep), 4 `feat/p19-image-generate` (`f2c3ba34`: the `media` app, the
  gated `image_generate` tool, `/media`, Postgres storage with ADR-009
  trash/retention, the `image` budget), 5 `feat/p19-tts-voices`
  (`9910bd14`: extra local voices, the owner's web-only voice choice and
  preview); closeout `chore/p19-closeout` (providers-and-media e2e over the
  real OpenAI-compatible adapter and an `httpx.MockTransport`,
  `AI_BUDGET_OVERRUN_SINCE` as the owner's deploy date, the branch-5
  review minors, runbook `docs/runbooks/providers-media.md`). Deferred:
  provider keys in the vault, chains/hints in a UI, mid-stream fallback,
  image editing/vision/`n > 1`, images to channels, company-workspace image
  cards, video/music, streaming TTS. The monthly `ai_budget_overrun`
  go/no-go, prices/ceilings, pool keys, cloud rows, live probes and local
  servers/models are the owner's steps. Phase 19 is the last phase of this
  plan.
- 2026-12-11: Phase 20 brief written
  (`docs/prompts/phase-20-flows-channels-v21/brief.md`, branch
  `docs/p20-brief`), "Flows and channels v2.1": the automation pieces the
  Phase 14-16 briefs deferred that need no owner hardware, account or
  money -- bounded step retries for reads and model calls only (never a
  write), internal-event triggers on `core.events` with a depth cap of 3
  and a tick-drained queue, error flows plus the `flows.notified` notices
  bridge, app-event poll triggers over opted-in flow reads (baseline, digest
  seen set, one run per poll in its own `flowpoll:` unattended context),
  email `channel_send` (gated, a new `Auto-Submitted: auto-generated`
  message to the paired address only) and IMAP IDLE with poll fallback;
  ADR-024 (Proposed) amends ADR-019, ADR-020 and ADR-022; revised after an independent review (REVISE: 3 major, 8 minor). Subflows, the
  OAuth2 helper, WhatsApp, Workshop and live-account work stay deferred.
  Next: `feat/p20-step-retries`.
- 2026-12-11: **Phase 20 (Flows and channels v2.1) complete** on
  `integ/phase-13` (ADR-024, Proposed until the owner's review):
  `feat/p20-step-retries` (merge `ff354c89`: bounded retries of `read` and
  `llm` steps only, the kept `read_unavailable` code, one step row and --
  for `llm` -- one `ModelUsage` row per attempt), `feat/p20-email-send`
  (`d0b9cd8a`: gated email `channel_send`, a new `Auto-Submitted:
  auto-generated` message to the paired address only, per-account cap),
  `feat/p20-event-triggers` (`a79da318`: internal-event triggers on
  `core.events`, depth captured at emit time and capped at 3, the
  tick-drained `FlowTriggerQueue`), `feat/p20-imap-idle` (`2b91604f`: IMAP
  IDLE on `imaplib`'s documented API with poll fallback, no new
  dependency), `feat/p20-error-flows` (`7a22da39`: error flows and the
  `flows.notified` notices bridge, never a notify text in a notice),
  `feat/p20-poll-triggers` (`adb52877`: poll triggers over opted-in flow
  reads in their own `flowpoll:` context, baseline and digest seen set,
  one run per poll); closeout `chore/p20-closeout` (the cross-app e2e
  `ops/tests/test_flows_channels_v21_e2e.py` with fakes only, the
  branch-4 review minors, runbook `docs/runbooks/flows-channels-v2-1.md`
  and the flows/channels "Known limits"). Deferred: subflows, the OAuth2
  helper, new keyed connectors, WhatsApp, Workshop, channel event kinds,
  provider webhooks, Sent-folder copies, HTML mail and attachments. The
  two-week go/no-go, the heartbeat, pairing an email contact and every
  live server check are the owner's steps.
- 2026-12-11: Phase 21 brief written
  (`docs/prompts/phase-21-subflows-github/brief.md`, branch
  `docs/p21-brief`), "Subflows and GitHub poll sources" (the owner's
  choice): a top-level `subflow` step runs a pinned callee (trigger
  `subflow`) as its own child run in its own unattended context, the
  parent waiting on it like on a card -- no approval inheritance, one depth
  cap of 3 shared with event links, shared step/output/time budgets, the
  error flow fired once for the root; GitHub `list_issues` /
  `list_pull_requests` as pollable reads over the existing MCP sidecar (items
  newly visible in the newest-20 window, keyed by number, a created-at guard
  against window slides, titles and metadata only, a Friday-owned
  reducer, `poll_rate_limited` with a one-hour backoff, the PAT gaining
  `issues: read` and staying in the sidecar); the flow list's error-flow
  warning in one query. ADR-025 (Proposed) amends ADR-019, ADR-024 and
  ADR-010. Next: `feat/p21-subflow-steps` and `feat/p21-github-polls` in
  parallel.
- 2026-12-11: **Phase 21 (Subflows and GitHub poll sources) complete** on
  `integ/phase-13` (ADR-025, Proposed until the owner's review): brief
  `docs/p21-brief` (merge `3ef0b928`), `feat/p21-subflow-steps`
  (`2d7baf10`: callee trigger and `subflow` step, child runs of pinned
  callees in their own unattended context, transitive drift, depth 3
  shared with event links, shared budgets, the root's error flow with
  `subflow_error_code`, preflight `flows_subflows`),
  `feat/p21-github-polls` (`7ca25d59`: `github_issues` /
  `github_pull_requests` as pollable reads with reconstructed pins, the
  reducer and error classifier, `poll_rate_limited`, preflight
  `connectors_github_polls`, `--github-probe`), `feat/p21-subflow-ui`
  (`ec10b44a`: picker, called-by, nested review, run links); closeout
  `chore/p21-closeout` (the e2e `ops/tests/test_subflows_github_e2e.py`
  with fakes only, the review minors -- the `flow.run_finished` backfill,
  the park time, the reaper's result standing -- runbook
  `docs/runbooks/flows-subflows-github.md` and the flows "Known limits").
  Deferred: parallel/looped/dynamic subflows, GitHub update triggers,
  bodies, comments, notifications, CI polls and webhooks. The PAT's
  `issues: read`, the sidecar rebuild, the first pin check and its
  expected version-3 schema commit, the probe and the two-week go/no-go
  are the owner's steps.
- 2026-12-12: Phase 7 brief written
  (`docs/prompts/phase-7-workshop/brief.md`, branch `docs/p7-brief`),
  "Workshop" (the owner's choice; kept as number 7 since d8 moved it to the
  backlog): the first module pack, `backend/apps/modules/workshop/` (app
  label `workshop`, off by default behind `WORKSHOP_ENABLED`, the
  kernel-never-imports-`apps.modules` contracts and a kernel-only CI job);
  declarative builds -- the model returns a strictly validated JSON part
  stream (closed primitive set incl. gears and extruded profiles, closed
  palette, text-only labels anchored to a real vertex, closed animations)
  or patch ops by part id, never code, so the backlog's sandboxed-iframe
  idea is replaced and a drill on both sides fails on any execution sink;
  `workshop.classify` / `workshop.build` / `workshop.change` through the
  gateway with registered prompt versions and a per-build cost receipt
  summed from `ModelUsage` by `call_id`; owner-web-only starts with
  per-build, per-day and `workshop` budget caps; immutable versions with
  model-free revert; a shelf that replays with zero model calls;
  server-side pure-Python tessellation feeding both the
  react-three-fiber stage and a binary STL export, plus JSON export;
  ADR-009 trash and retention. ADR-026 (Proposed). Vision in, the
  studio-photo finish, the voice route, hand tracking and print-service
  sends are deferred to Phase 7b. Next: `feat/p7-workshop-pack`.
- 2026-12-12: **Phase 7 (Workshop) complete** on `integ/phase-13`
  (ADR-026, Proposed until the owner's review): brief `docs/p7-brief`
  (merge `b7c4f210`), `feat/p7-workshop-pack` (`084ae878`: the first
  module pack `apps.modules.workshop` behind `WORKSHOP_ENABLED`, the
  kernel-never-imports contracts and the `backend-kernel-only` CI job, the
  part-stream validator and patch applier, immutable versions, revert,
  shelf, trash and retention, `ops.extensions` and `workshop_pack`),
  `feat/p7-workshop-geometry` (`de2ba782`: pure-Python tessellation, the
  mesh endpoint, binary STL and JSON exports), `feat/p7-workshop-builder`
  (`31ad52d0`: `workshop.classify|build|change` through the gateway, the
  `workshop` budget, `POST calls` with per-build/per-day caps, the run
  task, the lost-call sweep, the cost receipt), `feat/p7-workshop-ui`
  (`aa3467c5`: `/workshop`, the lazy three.js stage, BFF routes, the
  frontend drill); closeout `chore/p7-closeout` (the backend e2e
  `test_workshop_e2e.py` with a mocked gateway and the Playwright
  `frontend/e2e/workshop.e2e.ts` against the fake provider, FakeAdapter
  fixtures for the three purposes, the review follow-ups of 1–3, runbook
  `docs/runbooks/workshop.md`). Deferred (7b): vision in, the studio-photo
  finish, the voice route, hand tracking, print-service sends. Enabling
  the pack, checking the caps, the first real build (it costs money), the
  slicer check and the two-week go/no-go are the owner's steps.
- 2026-12-12: **Phase 7b brief written** (branch `docs/p7b-brief`,
  `docs/prompts/phase-7b-workshop-followups/brief.md`; ADR-027 Proposed).
  The owner chose the Workshop follow-ups Phase 7 deferred by name: (1) the
  voice route — a kernel registration point for pack-contributed wake
  routes (`assistant/extensions.py`, code matchers only, tried after every
  kernel route, `read`/`proposal` only, never `direct_home`) and a
  code-only `handoff` intent whose card links `/workshop?draft=<uuid>`;
  Workshop's `workshop.design` route stores the transcript as a 24-hour
  draft and the page prefills it, never submitting (zero `ModelUsage` and
  zero `WorkshopCall` rows from voice); (2) picture / floor-plan in — a new
  gateway image-input path (`complete(images=…)`, per-row
  `supports_vision`, fail-closed `vision_required`, a per-image worst-case
  token estimate in reservations, a `vision` block on every row, no
  bytes), stdlib PNG/JPEG metadata stripping (no Pillow, no server-side
  decoding), pack references with caps, trash and retention, and the
  purpose `workshop.build_from_image` (local by default; cloud only when
  the owner opts in per picture); (3) the studio-photo finish —
  `generate_image(reference_image=…)` behind `supports_image_reference`,
  `media.ImageReference` and an optional `reference_image` on the gated
  `image_generate` card, proposed from a label-free stage snapshot and
  approved on `/approvals`. The Workshop frontend drill gains one
  exact-path exception (`src/lib/workshop/encode-image.ts`). Branches:
  `feat/p7b-pack-routes` ∥ `feat/p7b-vision-gateway`, then
  `feat/p7b-workshop-picture-in` ∥ `feat/p7b-media-reference`, then
  `feat/p7b-studio-finish`, `chore/p7b-closeout`. Next:
  `feat/p7b-pack-routes` and `feat/p7b-vision-gateway`.
- 2026-12-13: **Phase 7b (Workshop follow-ups) complete** on
  `integ/phase-13` (ADR-027, Proposed until the owner's review):
  `feat/p7b-pack-routes` (merge `9e1cfedb`: `assistant/extensions.py`,
  the `handoff` intent and card, `workshop.design` and voice drafts),
  `feat/p7b-vision-gateway` (`43b42915`: per-row `supports_vision` /
  `supports_image_reference`, gateway image inputs, the stdlib input
  sanitiser, `set_provider_image_inputs`, `ai_image_inputs`),
  `feat/p7b-media-reference` (`40c17bae`: `media.ImageReference` and the
  card's reference picture), `feat/p7b-workshop-picture-in` (`3284e1ee`:
  `WorkshopReference`, "Görsel ekle", `workshop.build_from_image`),
  `feat/p7b-studio-finish` (`1f13a2d0`: "Stüdyo fotoğrafı" and
  "Görseller'den seç"); closeout `chore/p7b-closeout` (the backend e2e
  `test_workshop_7b_e2e.py` with a mocked gateway and the Playwright
  `frontend/e2e/workshop-7b.e2e.ts` against the fake provider; the review
  follow-ups of 1–5; two bugs the browser e2e found — a 406 on every
  picture-bytes route behind the BFF and a finish request enabled before
  the stage's scene mounted — fixed; runbook `docs/runbooks/workshop.md`
  §12; ADR-027 "Closeout"). Reviewing ADR-027, the first voice draft,
  choosing a vision row, the first picture build and studio finish (both
  cost money) and the two-week go/no-go are the owner's steps. Deferred
  (7c or later): pictures on change calls, several pictures per call,
  PDF/SVG plans, image editing beyond one reference, hand tracking,
  print-service sends.
- 2026-12-19: **Phase 22 brief written** (branch `docs/p22-brief`,
  `docs/prompts/phase-22-attachments/brief.md`; ADR-028 Proposed). Every
  planned phase is implemented (owner steps remain); this one takes the two attachment items earlier
  briefs deferred. The owner can attach PNG/JPEG pictures and text, Markdown
  or PDF documents to a web chat turn. Such a turn only reads and answers (no
  router, tools, connectors or cards); the model is local unless the owner
  allows the cloud for that attachment in that message; nothing is re-sent on
  later turns. A document's text can be saved to the knowledge base through
  the existing service, private by default. PDF uses `pypdf` in a limited
  child process, in branches that can be dropped. Branches:
  `feat/p22-attachment-store`, then `feat/p22-attachment-turns` ∥
  `feat/p22-pdf-text`, then `feat/p22-chat-attachments-ui`,
  `feat/p22-pdf-ui`,
  `feat/p22-attachment-knowledge`, `chore/p22-closeout`. Deferred: pictures
  on Workshop change calls, streamed picture answers, OCR, other channels.
  Next: `feat/p22-attachment-store`.
- 2026-12-19: **Phase 22 (attachments) complete** on `integ/phase-13`
  (ADR-028, Proposed until the owner's review): `feat/p22-attachment-store`
  (merge `d1391664`: the kernel app `attachments`, retention, the purge key),
  `feat/p22-pdf-text` (`2e703c20`: `pypdf` in a limited child process),
  `feat/p22-attachment-turns` (`cff4d0e3`: `chat.vision`, `chat.document`,
  local by default), `feat/p22-chat-attachments-ui` (`7f61de05`),
  `feat/p22-pdf-ui` (`785089ae`), `feat/p22-attachment-knowledge`
  (`dae5eaf6`); closeout `chore/p22-closeout` (the backend e2e
  `test_attachments_e2e.py`, the extended Playwright
  `frontend/e2e/web-attachments.e2e.ts`, review follow-ups, runbook
  `docs/runbooks/attachments.md`, ADR-028 "Closeout"). Reviewing ADR-028,
  installing a local model, the first picture and PDF, the monthly `pypdf`
  review and the two-week go/no-go are the owner's steps. Deferred as in the
  brief.

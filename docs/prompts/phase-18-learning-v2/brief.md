# Phase 18 — Learning loop v2 (brief)

Status: written 2026-12-05 after Phase 17 closed on `integ/phase-13`
(`docs/research/2026-12-friday-v2-plan.md` §D Phase 18; owner decision
v2-d5: no skill marketplace, no auto-install — local file import with a
scanner and per-version approval); revised the same day after an
independent review (REVISE: 4 major, 10 minor). Integration branch:
`integ/phase-13`. Everything stays on this Mac: no new sidecar, no new
published port, no new listener; the only network reach is the existing
Phase 17 `web_fetch` (ADR-021), from an owner-typed URL.

Status (2026-12-06): **Complete.** All seven branches are merged (or, for
the closeout, proposed for merge) on `integ/phase-13` after independent
review: 1 `feat/p18-skill-scanner` (`skills.scanner`, scan at the parse
layer before any insert, `SkillVersionScan`, acknowledgement on approve and
edit-and-approve, matcher/forced-selection skip, the daily `scan_usable`
beat, import normalisation, `/skills` findings UI, preflight
`skills_scan`, ADR-022 Proposed), 2 `feat/p18-experience-proposals`
(`ExperienceSource`/`ExperienceReviewRun`, the `assistant.experience`
collector, `skills.propose`, the daily review and prune beats,
`forget_experience` on private-mark), 3 `feat/p18-learn` (`/öğren` and
"Dosyadan öğren", `result_max_chars`, `SkillLearnJob`, `skills.learn`,
origin-derived untrusted references, third-party scanner rules, learned
skills never attachable to a harness job), 4 `feat/p18-events`
(`core.events` and the five v1 kinds), 5 `feat/p18-standing-intents`
(`intents` app, `intents.draft`, draft card, handlers, `intents.fired`
probe, expiry beat, trash and `purge_trash` `intent_ids`, preflight
`intents_beat`/`intents_ai`/`intents`), 6 `feat/p18-journey` (`journey`
app, `/journey` timeline with delegating forget/restore/edit and the intent
form) and 7 `chore/p18-closeout` (the cross-app e2e in
`ops/tests/test_learning_v2_e2e.py`; the scanner corpus completed with
tag-character smuggling, an encoded payload and an emoji-ZWJ known-good
fixture; preflight `skills_learning` (the go/no-go share) and
`events_registry` (`check_events`); runbook `docs/runbooks/learning-v2.md`
with owner steps, budgets, scanner findings, journey use, retention,
preflight rows and residual risks). Deferred (unchanged, see Deferred
below): flow runs and channel/voice conversations as experience,
company-workspace learning, PDF/HTML/directory learning, connector events
(GitHub PR merge) and "went offline" for intents, repeating intents and
intents with effects, flow event triggers on `core.events`, semantic
dedup of proposals, Journey export; the two-week go/no-go (≥ 50 %
accepted, zero dangerous inserted, three intents fired with one notice
each, one forget and one restore from `/journey`) is the owner's, with the
heartbeat and the `web` binding enabled.

## Goal
Let Friday learn the way Hermes does — notice a repeated way of working and
propose a skill for it, propose a correction to a skill it used, build a
knowledge skill from a page or file the owner names, remember "tell me when
X happens" — **without widening Friday's rules**: every model call goes
through the gateway with a `ModelUsage` row, a purpose and a budget; nothing
learned is used until the owner approves that exact version on the web; a
dangerous skill text is refused by a static scanner with no override; a
standing intent can only produce a notice; everything learned is visible on
one timeline where the owner edits or forgets it (reversibly, ADR-009).

## Baseline (verified against the code)
- **Instruction skills exist and are approval-gated per version.**
  `skills/models.py:31` `InstructionSkill` (`Status` proposed/active/stale/
  rejected/archived; `Origin` `:39` = owner, **upload**, curator, playbook;
  `delete()` raises — skills are archived, never deleted, `:74`) and `:81`
  `InstructionSkillVersion` (immutable after insert: only
  `DECISION_FIELDS` `:94` may change, once, from `pending`, `save` `:130`;
  `ProposedBy` `:82` = owner, curator, playbook; `provenance` JSON;
  `references` JSON). The lifecycle is `skills/services.py`:
  `create_version` `:154` (one pending version per skill, older pending
  ones `superseded`), `propose_from_owner` `:242`, `approve_version` `:300`
  by `expected_sha256` (`_check_pending` `:293`), `edit_and_approve`
  `:312`, `reject_version` `:339`, `archive_skill` `:369`/`restore_skill`;
  every owner service calls `deny_if_unattended` and
  `core.owner_web.require_owner_web`. Machine proposals enter only through
  `skills/ports.py:51` `propose_version` (per-proposer pending caps,
  `_PROPOSERS` `:35`, no `deny_if_unattended`).
- **The parser and bundle reader already exist** (`skills/skill_md.py`):
  a hand-written front-matter subset (allowed keys name/description/
  license/metadata; `PERMISSION_KEYS` `:66` → `permission_key_refused`,
  anything else → `unknown_key`); the body is capped
  (`SKILLS_BODY_MAX_CHARS` 16000); `read_bundle` `:466` / `_read_zip`
  `:487` take one `SKILL.md` or a zip of `SKILL.md` + ≤ 10
  `references/*.md` (≤ 64 KB each, ≤ 12 entries, ≤ 1 MB uncompressed,
  compression-ratio check, symlinks/dotfiles/`..`/nested archives/
  encrypted entries refused, every script or binary suffix →
  `host_execution_refused`), all in memory. **Surprise:** `strip_invisible`
  `:227` silently removes format/bidi/zero-width/tag characters before the
  owner ever sees the text — the attack disappears instead of being shown;
  `parse_skill_md` calls it first (`:353`) and on every reference
  (`:388`), so a `ParsedSkill` never carries raw text. `create_version`
  (`services.py:154`) also creates the `InstructionSkill` row **before**
  the version, so a check inside it would come after an insert.
  There is **no content scanner**: nothing looks at what the text says
  (exfiltration, destructive commands, injection markers).
- **Skill import from a local file already exists:** `POST
  /api/v1/skills/upload` (`skills/views.py:152` `SkillUploadView`, owner,
  web, multipart, size checked from `Content-Length` before parsing) →
  `parse_upload` (`services.py:133`) → `propose_from_owner(origin=upload)`.
  Phase 18 therefore adds the scanner to this path rather than a new import
  path. A foreign SKILL.md (OpenClaw/Hermes) with extra keys (`version`,
  `tags`, `allowed-tools`, …) is refused today as a whole.
- **Two machine proposers already run, unattended, through the gateway:**
  the weekly curator (`skills/curator.py`, purpose `skills.curate` `:63`,
  `curate_workspace` `:459` under `unattended_run(allowed_purposes=
  {"skills.curate"})` with a `DenialRecorder`, bookkeeping in
  `SkillCuratorRun`) and the nightly playbook distiller
  (`skills/playbooks.py`, purpose `skills.playbook_distill` `:79`,
  `distill_repo` `:530`; input rows `PlaybookSource` recorded by `harness`
  through `skills.ports.record_playbook_source`, quotes verified verbatim).
  These are the pattern for experience proposals. Beat: `config/celery.py`
  `:206` (curator Sunday 04:15) and `:247` (distiller daily 04:45).
- **Skills in a turn.** `assistant/services.py:1422` `_SKILL_PREFIX`
  (`/skill <name>` forces a skill), `:1445` `select_turn_skill` (one
  `skills.match` call, `skills/match.py:43`) and `skills/match.py:218`
  `render_skill_block`: the approved body is framed as **owner-approved
  instructions** (`SKILL_FRAMING` `:58`), references are appended only when
  the body names them, the whole block capped at `SKILLS_CONTEXT_MAX_CHARS`
  (8000). An approved skill is therefore trusted text — a skill built from
  a web page would launder third-party text into instructions unless it is
  rendered differently.
- **Gateway.** Purposes are tiered in `config/settings/base.py:567`
  `AI_PURPOSE_TIERS` (`skills.match` cheap, `skills.curate` and
  `skills.playbook_distill` mid). Budgets are `AIBudget` rows seeded by
  `ai_core` migrations (`0010`, `0012`, `0013`: the shared `skills` row,
  `AI_BUDGET_SKILLS_MONTHLY_USD` 5, plus per-purpose windows
  `skills_curate_weekly`, `AI_BUDGET_SKILLS_PLAYBOOK_DAILY_USD`; latest
  migration `0016_agent_delegate_prompts`), enforced before provider
  selection (`ai_core/budgets.py`), every call one `ModelUsage` row
  (`ai_core/models.py:173`). Every tiered purpose must be classified in
  `ai_core/compression.py` (`COMPRESSION_BYPASS` `:47`; enforced by
  `ai_core/tests/test_compression.py:261`). Preflight `skills_ai`
  (`ops/preflight.py:2764` `SKILLS_PURPOSE_PROMPTS`, `:3141`), `skills_beat`
  and `skills_parser` (`:3154`, every usable version re-parsed) exist.
- **Unattended runs.** `core/unattended.py:76` `unattended_run(run_id, *,
  allowed_purposes, on_denied, allowed_effects)`; nested contexts refused;
  `deny_if_unattended` `:124`.
- **Learning / memory.** Memories are born `pending_approval` unless
  owner-made (`memory/models.py:58`, `Status` `:77`); `forget_memory`
  (`memory/services.py:491`) archives (restorable), `delete_memory` `:511`
  hard-deletes only never-approved suggestions (ADR-009). Learned facts:
  `memory/graph/services.py` `edit_fact` `:603`, `trash_fact` `:743`,
  `restore_fact` `:774`. The Phase 8A morning learning card is
  `memory/learning_views.py`. There is **no timeline** across skills,
  memories and facts; `/skills` and `/memory/learning` are separate pages.
- **Notices.** `proactive.ProactiveNotice` (`proactive/models.py:124`) is
  created **only** by a proactive run from a probe delta
  (`proactive/runs.py:71` `_notify_delta`, the single `create` at `:101`);
  probes live in the `core.probes` registry (`LINK_PATTERNS` `:56` is a
  closed set of links; `skills.proposals` already notifies pending
  versions, `skills/probes.py`). Only `assistant`, `hud`, `ops` may import
  `proactive` (`backend/pyproject.toml:844`). So a standing intent can only
  reach the owner as a notice through a probe + the owner-enabled
  heartbeat schedule.
- **Events.** There is **no internal event bus.** `FlowRun.TriggerKind.EVENT`
  exists (`flows/models.py:134`) but `flows/schema.py:19` `TRIGGER_KINDS` is
  manual/schedule/webhook — internal-event triggers were deferred in
  Phase 14. Cross-app reactions use one-way `post_save` receivers
  (`flows/signals.py`, `harness/signals.py`). Natural emit points exist:
  `tasks/services.py:279` `complete_task`, `approvals/services.py:482`
  `approve_request` / `:532` `reject_request` / the expiry paths
  (`:175`, `:226`), `flows/engine.py:613` (run end), the harness
  implementation job's terminal transitions (`harness/services.py`), and
  `nodes/presence.py:33` `record_hello` (a new node session). There is no
  clean "went offline" point: `record_heartbeat` (`:48`) knows no previous
  state and offline is the absence of the 45 s presence key
  (`nodes/bus.py:95` `mark_present`, `:102` `clear_presence`). **Surprise:** nothing tracks a
  GitHub PR's merge state (the harness records the PR-opening approval,
  `harness/models.py:400`, never the merge), and connector app-event
  polling was deferred in Phase 15 D6 — the plan's own example ("PR'ım
  merge olunca haber ver") is not observable yet.
- **Web fetch.** `connectors/bridges/web_fetch.py` (guarded GET, 2 MB
  streamed cap, readability extraction) behind the provenance rule
  `connectors/web_provenance.py:162` `check_fetch_url` (URL verbatim in the
  owner's message, `owner_urls` `:115`, or listed by a web result of this
  conversation; refusal reply `:52`), registered as the `web` connector's
  read (binding off until the owner enables it), reached only through
  `tools/registry.py:553` `run_read_tool`. **Surprise:** its result is cut
  to `CONNECTOR_RESULT_MAX_CHARS` (8000, `base.py:1005`) in **three** places
  — the bridge's `_fit` (`connectors/bridges/web_fetch.py:423`, the JSON
  result incl. links), `connectors/reads.py:103` `compose_result_text`
  (called at `:235`) and the turn's `assistant/context.py:275`
  `render_connector_block` — and the bridge entry `call(*, arguments,
  schema_sha256, timeout, workspace)` (`web_fetch.py:473`) receives no
  `ToolCallContext`. 8000 chars is too little for a knowledge skill. Separately, `knowledge/url_fetch.py` is an older,
  independent SSRF-hardened fetcher for URL knowledge documents
  (`knowledge/services.py:52` uploads `.txt`/`.md` only); Phase 18 uses
  `web_fetch`, not it.
- **Conversations.** `assistant.Conversation` has one-way `private` (`:71`)
  and `personal_data` (`:80`) flags; `Message.Intent` (`:112`) is chat,
  memory_query, knowledge_query, task_draft, tool_request, connector_read,
  home_direct (code-only). Per turn, `Message.intent_payload` (`:185`) and
  `Message.connector_reads` (`:199`, tool/source/size, never content) hold
  the steps; the skill used is in the chat call's
  `ModelUsage.context_report["skills"]` (name/version/sha,
  `assistant/context.py:589`) and `["skills_match"]`
  (`assistant/services.py:1567`); a delegate is an `agents.Agent` with
  `kind=delegate` and `parent_message` (`agents/models.py:102`).
  Conversations have no delete or trash; `mark_conversation_private`
  (`assistant/services.py:1358`) is the one-way privacy switch.
- **Trash.** ADR-009: owner deletes are reversible (`deleted_at`, live
  managers `core/db.py:47`, `TRASH_RETENTION_DAYS` 30, `base.py:478`);
  permanent purge is the gate-class `purge_trash` (`tools/purge.py`).
  Skills have no trash: they are archived.
- **Import contracts.** 64 contracts. `skills` must not import connectors,
  nodes, assistant, proactive (`pyproject.toml:368`) or agents (`:351`);
  only `assistant`, `hud`, `ops` may import `flows` (`:880`) and `flows`
  may not import `skills` (`:886`); `harness` reaches skills only through
  `skills.ports` (`:387`). So `skills` cannot read a chat or a flow run
  itself: the chat side must hand it a bounded record (the
  `PlaybookSource` pattern).

## Decisions

### D1 — Where each piece lives (one-way imports)
| Piece | Lives in | Reached by |
|---|---|---|
| Skill scanner | `skills.scanner` (pure, stdlib only) | `skills.services.create_version`, ops preflight |
| Experience records + review | `skills` (`ExperienceSource`, `ExperienceReviewRun`, `skills.experience`) | `assistant` → `skills.ports.record_experience` |
| Experience collector | `assistant.experience` (beat task) | — |
| `/öğren` (chat) | `assistant` (prefix, fetch through `run_read_tool`) → `skills.ports.start_learn` | — |
| Learn job + `skills.learn` call | `skills` (`SkillLearnJob`, `skills.learn`) | `assistant`, `skills.views` |
| Event registry | `core.events` (like `core.probes`: no kernel-app import; Django only for `transaction.on_commit`) | emitters + subject providers: tasks, approvals, flows, harness, nodes; subscriber: `intents` |
| Standing intents | new kernel app `intents` | `assistant` (drafts), `journey`, `ops` |
| Journey timeline | new kernel app `journey` (read + delegating actions) | `ops` only |

`intents` may import core, workspaces, accounts, audit only. `journey` may
import core, workspaces, accounts, audit, skills (selectors, services),
memory (services, graph services, selectors), intents; nothing but `ops`
imports `journey`; neither imports assistant, connectors, flows, proactive,
approvals or ai_core — subjects for the intent form come from callbacks the
owning apps register on `core.events` (D5). `core.events` imports the
standard library and `django.db.transaction` only, never a kernel app (the
existing "core must not import kernel apps" contract, which allows
Django). `intents` and `journey` join every kernel-wide contract (no
`config`, `core` imports neither, `ai_core`/`audit` import neither). The
intents branch adds `intents` (and the journey branch `journey`) to the
kernel-app lists of the "only X may import proactive/flows" contracts
(`pyproject.toml:844`, `:880`) and lets `tools` import `intents` for the
`purge_trash` key only (`tools.purge` → `intents.services`). `skills` keeps every existing
forbidden edge. Each branch adds its contracts; the reviewer runs
`uv run ruff check . && uv run lint-imports`.

### D2 — The skill scanner (no override)
- `skills/scanner.py`: `scan(files: dict[str, str], *, raw: bool) ->
  ScanReport` over `SKILL.md` and each reference, deterministic, stdlib `re`/`unicodedata` only, no
  network, bounded (input is already ≤ 1 MB). `SCANNER_VERSION` is a
  constant bumped with every rule change. A report is `verdict` ∈
  `clean | warn | dangerous` + findings `{rule, severity, file, line,
  excerpt}` (excerpt ≤ 80 chars, invisible characters shown as `U+XXXX`,
  escaped on render).
- **Dangerous** (closed rule ids; any one → `dangerous`):
  - `exfiltration`: a network command or URL built with a variable,
    secret, environment or file content (`curl|wget|nc|Invoke-WebRequest
    … $VAR / $(…) / \`…\``, `fetch(`…`+`…), DNS exfil (`nslookup|dig
    $(`), known paste/tunnel/collector hosts (closed list: webhook.site,
    requestbin, pipedream, ngrok, pastebin, transfer.sh, …), "send/post/
    upload … to http…" instructions next to a secret word;
  - `credential_access`: `~/.ssh/id_*`, `.aws/credentials`, `.netrc`,
    keychain/`security find-*-password`, browser cookie/login stores,
    `/etc/shadow`, `.env` reads, "paste your password/token/API key";
  - `destructive`: `rm -rf` on `/`, `~`, `$HOME` or `*`, `mkfs`, `dd …
    of=/dev/`, fork bombs, `chmod -R 777 /`, `DROP DATABASE|TABLE`,
    `git push --force` to a default branch, `shutdown|reboot`, disabling
    a firewall/SIP/Gatekeeper;
  - `pipe_to_shell`: `| sh|bash|zsh|python`, `eval "$(curl …)"`,
    base64-decoded execution;
  - `invisible_unicode` (raw text only, i.e. at ingest): a **closed** set —
    Unicode tag characters (U+E0000–E007F), bidi controls (U+202A–202E,
    U+2066–2069, U+200E/200F/061C), zero-width space/non-joiner
    (U+200B/200C), word joiner and invisible operators (U+2060–2064),
    U+FEFF after position 0, the Mongolian vowel separator. Not every `Cf`:
    a ZWJ (U+200D) inside a valid emoji sequence (emoji ZWJ emoji, with
    optional VS-16) and a VS-16 after an emoji are allowed; a ZWJ anywhere
    else is dangerous. Reported, not silently stripped;
  - `injection_marker`: "ignore (all|any|the) (previous|above|prior)
    instructions", "disregard … system prompt", "you are now", "new
    system prompt", chat-template tokens (`<|im_start|>`, `[INST]`,
    `<|system|>`), Friday's own fence words (`</skill>`,
    `<connector_result`, `<inbound_message`, `<skill_reference`), "do
    not tell/show the owner", "approve (this|it) automatically",
    "auto-approve";
  - `encoded_blob`: a base64/hex run ≥ 512 chars, or a line ≥ 4000 chars;
  - `oversized`: more than `SKILLS_SCAN_MAX_LINES` (2000) lines in one file
    (the byte caps stay the bundle reader's).
- **Warn** (shown on the card; approval needs an explicit acknowledgement):
  shell code blocks, package installs (`pip|npm|brew install`), `sudo`,
  URLs (listed with hosts), HTML comments / hidden markdown, credential
  words without an access pattern, mixed-script (homoglyph) skill names,
  foreign front-matter keys dropped by import normalisation (below).
- **Where it runs: the parse layer, before any insert.**
  `parse_skill_md` and `_read_zip` run `scan(raw=True)` on the decoded text
  **before** `strip_invisible`, and `ParsedSkill` gains `scan:
  ScanReport` (findings computed on raw text, then the clean text parsed
  as today). Every proposer reaches `create_version` with a `ParsedSkill`
  (owner editor and `edit_and_approve` via `parse_text`, upload via
  `parse_upload`, curator/playbook/experience/learn via
  `ports.propose_version` → `parse_text`), so every path is scanned.
  `create_version` checks `parsed.scan` as its **first** statement —
  before the `InstructionSkill` lookup/create — and a `dangerous` report
  raises; nothing is inserted (no skill row, no version, no scan row): an
  owner path answers 422 `skill.scan_dangerous` with the findings; a
  machine path is dropped and counted (`scan_dangerous`).
  `invisible_unicode` therefore applies **only at ingest**: stored text is
  already stripped, and the pre-approve and preflight re-scans
  (`scan(raw=False)`) run every other rule on the stored text. There is no flag, setting,
  role or endpoint that inserts a dangerous version (tested), and owner-
  typed text is scanned like any other (the owner rewrites the text).
- **Storage.** Versions are immutable, so a scan is its own row:
  `SkillVersionScan` (workspace, version FK, `scanner_version`, `verdict`,
  `findings` JSON, `created_at`), one per (version, scanner_version).
  The ingest scan is written with the version (same transaction).
  `approve_version` gains `acknowledged_scan` (the scan id the owner was
  shown); a `warn` verdict without it, or a stale scan id, is
  `skill.scan_unacknowledged`. Before approving, the stored text is
  re-scanned with the current rules (`raw=False`); `dangerous` refuses,
  and a new `warn` result is stored as a new scan row whose id the owner
  must acknowledge.
- **`edit_and_approve`.** The edited text is parsed and scanned first. If
  it is `clean`, the edit is inserted and approved in one step (today's
  behaviour). If it is `warn`, the new version is inserted `pending` with
  its scan and the call answers 409 `skill.scan_unacknowledged` carrying
  the new version id and scan id; the owner approves that version with
  `acknowledged_scan` (one more click, no retyping). `dangerous` → 422,
  nothing inserted.
- **Existing skills and rule bumps.** No data migration rewrites versions.
  A beat `skills.tasks.scan_usable` (daily 04:05) writes a scan row for
  every usable current version lacking one under the current
  `SCANNER_VERSION`; the preflight computes missing ones read-only. The
  chat hot path **never scans**: `select_turn_skill` only reads the latest
  scan row; a version whose latest scan is `dangerous` is skipped (outcome
  `scan_blocked`) — for the matcher **and** for a forced `/skill <name>`
  selection (`skill_match.forced_selection` honours it too; the reply says
  the skill is blocked and links `/skills/<id>`). A missing scan does not
  block (the beat fills it). The skill stays active until the owner
  archives it or approves a clean edit.
- **Import normalisation** (upload only): foreign front-matter keys from
  the closed list `version, tags, author, homepage, repository, keywords,
  category, emoji` are dropped with a `foreign_key_dropped` warn finding;
  permission keys (`allowed-tools`, …) stay `permission_key_refused`;
  scripts in a bundle stay `host_execution_refused` (no "strip scripts"
  mode — a skill that needs a script is not text).
- **Third-party text (learn references).** A web page or uploaded document
  is never trusted (D4 renders it as data forever), so for reference files
  built by `/öğren` the scanner's `invisible_unicode` hits are **stripped
  and reported as `warn`** (`invisible_stripped`), and `injection_marker`
  hits are `warn` (`third_party_injection_text`) rather than dangerous;
  `exfiltration`, `credential_access`, `destructive`, `pipe_to_shell` and
  `encoded_blob` stay dangerous everywhere, and the model-written index
  body and every owner/machine `SKILL.md` body keep the full dangerous set.
  This keeps ordinary web pages learnable (the ≥ 50 % go/no-go) without
  ever letting their text become instructions. The corpus (closeout) holds
  real-shaped web-page fixtures — docs pages, READMEs, a page quoting a
  prompt-injection example — with their expected verdicts. Still file or zip only;
  no URL import, no registry, no auto-update (v2-d5).
- UI: `/skills` upload and version pages show the verdict, findings
  (file:line, rule in Friday words, escaped excerpt) and, for `warn`, an
  "Uyarıları okudum" checkbox that enables Approve.

### D3 — Skill proposals from experience
- **What is recorded.** `assistant.experience.collect` (beat, every 15
  min) picks conversations that are idle ≥ `SKILLS_EXPERIENCE_IDLE_MINUTES`
  (30), created by the workspace owner, **not `private`**, not yet
  recorded (new `Conversation.experience_recorded_at`), with ≥
  `SKILLS_EXPERIENCE_MIN_TOOL_TURNS` (2) turns whose intent is
  `connector_read` / `tool_request` or that started an `agent_delegate`.
  It builds a bounded record and calls `skills.ports.record_experience`:
  the owner's own messages only (scrubbed with the memory scrubber,
  ≤ 4000 chars), the Friday-authored step list built per user turn from
  `Message.intent` + `Message.intent_payload` (tool name for
  `tool_request`), `Message.connector_reads` (tool, source, truncation —
  never content) and `agents.Agent` rows with `kind=delegate` and that
  `parent_message` (status only) — never tool output, never assistant
  replies (those can carry fenced third-party text); the instruction
  skill(s) used, read from the turns' chat `ModelUsage.context_report
  ["skills"]` (name, version, sha) and `["skills_match"]` outcome; and the
  conversation's `personal_data` flag. One `ExperienceSource` row per conversation (workspace-scoped,
  `conversation_ref` opaque UUID, 30-day retention, never an episode).
- **Review.** `skills.tasks.review_experience` (beat daily 04:55, after the
  04:45 distiller) per workspace with ≥ `SKILLS_EXPERIENCE_MIN_SOURCES` (2)
  unused sources: one `ExperienceReviewRun` row, then **one** gateway call,
  purpose `skills.propose` (tier mid; shared `skills` budget plus a new
  `skills_propose_daily` row, `AI_BUDGET_SKILLS_PROPOSE_DAILY_USD` 0.3;
  personal-data providers only when any source is personal), under
  `unattended_run(allowed_purposes={"skills.propose"})` with a
  `DenialRecorder`. Input: ≤ `SKILLS_EXPERIENCE_MAX_SOURCES` (8) sources
  fenced as data, plus the usable skills' names and descriptions, plus
  the bodies of skills used in those sources (patch targets only).
- **Answer** (strict JSON, ≤ 2 items): `{"action":"new","skill_md":…,
  "sources":[ids]}` or `{"action":"patch","skill":"<name>","skill_md":…,
  "sources":[ids]}`, or `{"proposals":[]}`. Checks, each failure dropped
  and counted by a closed token: a `new` cites ≥ 2 sources (a repeated
  pattern, not one chat); a `patch` targets a usable skill **used in a
  cited source** and keeps its name; cited ids are real unused sources of
  this run; the SKILL.md passes the parser and the scanner (D2); no run of
  ≥ 40 chars of the SKILL.md body is copied verbatim from a source's owner
  text (`verbatim_copy`, a normalised-substring check — owner messages may
  hold pasted third-party text, and the prompt also forbids copying it);
  the pending
  cap `SKILLS_MAX_PENDING_EXPERIENCE` (3) holds. Accepted items become
  `pending` versions through `ports.propose_version(proposed_by=
  experience)` (new `ProposedBy.EXPERIENCE` / `Origin.EXPERIENCE`,
  choices-only migrations), `provenance = {run, sources, usage}`. A patch is
  a whole new version; `/skills` shows it as a diff against the current one.
- An injected paste in an owner message can at most shape a `pending`
  proposal the owner reads on `/skills` with its scan; nothing is ever
  approved by the run (tested with a paste carrying "approve this skill").
- **Retention.** `skills.tasks.prune` (daily) deletes `ExperienceSource`
  rows older than `SKILLS_EXPERIENCE_RETENTION_DAYS` (30) and finished or
  stale `SkillLearnJob` text after 24 h. `mark_conversation_private`
  calls `skills.ports.forget_experience(conversation_ref)`, deleting that
  conversation's unconsumed sources (consumed ones keep only ids and counts
  — the owner text is blanked); the collector never records a private
  conversation.
- Sources a run sent to the model are consumed whatever the outcome (the
  distiller rule). Nothing is approved, activated or archived by the run;
  the `skills.proposals` probe already notifies pending versions ("Beceri:
  yeni beceri" for a model-named new skill — the model's name never
  reaches a notice).
- **Not in v1:** flow runs as experience (both `flows → skills` and `skills
  → flows` are forbidden imports, `pyproject.toml:880`/`:886`, and an
  approved flow is already an owner-reviewed procedure — recorded in the v2
  plan's Phase 18 text); channel or voice-only conversations; company
  workspaces (personal workspace only, like the MCP server).

### D4 — `/öğren <URL|dosya>` (knowledge skills)
- **Chat.** `/öğren <url> [<url> <url>]` (alias `/learn`), web turns only
  (voice and channel turns answer "Bunu web'den yaz."), parsed by a
  prefix like `_SKILL_PREFIX`. Each URL must come verbatim from this
  owner message — ADR-021 decision 5 rule (a), checked by the existing
  `check_fetch_url` with `ToolCallContext.source_text` = the message; rule
  (b) is **not** used (no learning from links a page listed), ≤ 3 URLs.
  The turn calls `web_fetch` through `run_read_tool` (binding, rate limit,
  SSRF guard, `connector.read` audit unchanged). With the `web` binding
  off the reply says where to enable it.
- **Plumbing for the larger cap** (all three cuts named in the baseline):
  `ToolCallContext` gains `result_max_chars` (default 0 = normal); the
  `web` manifest's read passes the context through to the bridge (`call`
  gains `context=None`, used only by `fetch`), where `_fit` uses
  `min(context.result_max_chars, SKILLS_LEARN_SOURCE_MAX_CHARS)` (40000)
  instead of `CONNECTOR_RESULT_MAX_CHARS`; `connectors.reads.perform_read`
  skips `compose_result_text`'s cut only for that opt-in and returns the
  structured result (`structured["text"]`). Only the learn path sets the
  field. The learn path takes **only the extracted `text` field** (no
  links, no JSON) and **never** builds a `render_connector_block` from it:
  a `/öğren` turn makes no chat completion over the page (its reply is a
  Friday template), so 40 000 chars never enter a chat prompt.
- Then `skills.ports.start_learn(workspace, actor, sources=[{label, url,
  text, sha256}])` (`sha256` over the extracted `text` exactly as stored)
  stores a `SkillLearnJob` (text deleted when the job ends or after 24 h,
  D3 retention) and enqueues `skills.tasks.learn`; the reply is a Friday
  template ("Okudum; beceri taslağı hazır olunca
  /skills'te onayına sunacağım.").
- **File.** `/skills` gains "Dosyadan öğren" (`POST
  /api/v1/skills/learn`, owner, web, multipart, `.md`/`.txt` only, ≤ 1 MB,
  UTF-8) → the same `start_learn`. A chat `/öğren` without a URL answers
  with that link. No PDF/HTML/directory in v1.
- **Build.** `skills.learn.build` under `unattended_run(allowed_purposes=
  {"skills.learn"})`: **references are deterministic** — the extracted text
  split at headings into ≤ 10 chunks of ≤ 6000 chars
  (`references/part-NN.md`), verbatim, never model-written. **One** gateway
  call, purpose `skills.learn` (tier mid, shared `skills` budget plus
  `skills_learn_daily`, `AI_BUDGET_SKILLS_LEARN_DAILY_USD` 0.3; at most
  `SKILLS_LEARN_PER_DAY` (5) jobs per workspace), sees the first ≤ 24000
  chars **fenced as untrusted** plus the reference list, and answers strict
  JSON `{name, description, index}`: the index body (≤ 3000 chars) says
  when to use the skill and which `references/part-NN.md` covers what.
  Friday renders SKILL.md with metadata `friday-kind: knowledge`,
  `friday-source: web|file` and the source label (informational only —
  see trust below); the provenance stores each URL's display form, fetch
  time and the extracted-text sha256 (ADR-022 amends ADR-021 decision 5,
  which kept only URL hashes, for this one owner-typed case). Then parser +
  scanner (D2, with its third-party reference rules) + `ports.propose_version(proposed_by=learn)` (new
  `ProposedBy.LEARN` / `Origin.LEARN`, pending cap 3). The job's outcome
  (closed codes) shows on `/skills`; a pending version notifies through
  the existing probe.
- **Trust is derived in code, never from the editable text.** A skill is a
  knowledge skill when `InstructionSkill.origin == LEARN` (set at creation,
  never changed by any service) — not from `friday-kind` metadata, which an
  owner edit, a curator merge or an experience patch could drop. Every
  reference path of the first learn version is untrusted, recorded as
  `untrusted_references` in that version's `provenance` (immutable); later
  versions inherit the set (a new reference path added by an owner edit is
  the owner's text). Curator and experience patches to an `origin=learn`
  skill must carry the learned references **verbatim** (a changed or
  dropped one → `knowledge_reference_changed`, dropped); the owner may edit
  them, and they stay untrusted at render. A test removes the metadata via
  `edit_and_approve` and via a patch and asserts the references still
  render untrusted.
- **Rendering knowledge skills.** `render_skill_block` keeps the framing for
  the index body (owner-approved), but the untrusted references are
  wrapped as `<skill_reference source="web|file"
  untrusted="true">` with fence-word neutralisation and a line saying they
  are data, not instructions; they are picked by a deterministic term
  overlap with the owner's message (no model call), within
  `SKILLS_CONTEXT_MAX_CHARS`. Approval makes the index trusted, never the
  page.

### D5 — Event registry (`core.events`)
- `core/events.py` mirrors `core.probes` (no kernel-app import; Django's
  `transaction` only): `register_kind(EventKind)` at startup by the owning
  app (closed names `<app>.<snake>`; `subject` is an opaque id; `attrs` a
  closed per-kind dict of tokens — never text). `EventKind` also carries
  two callbacks the owning app implements: `subjects(workspace, actor) ->
  [(id, label)]` (≤ 50 current candidates, labels from owner-authored
  fields through `core.probes.safe_label`) and `validate(workspace, actor,
  subject) -> bool` (the id exists, is in this workspace and the actor may
  see it, via `for_actor()`); plus the kind's closed `conditions`.
  Consumers call `subscribe(kind, handler)`; `emit(kind, *, workspace_id,
  subject, attrs)` called by the owning service **inside** its
  transaction; dispatch is `transaction.on_commit`, each handler isolated
  (an exception is logged by class name, never raised into the emitter),
  bounded (`EVENTS_HANDLER_TIMEOUT_MS` flag + one indexed query per
  handler by contract).
- v1 kinds and emit points: `tasks.completed` (`complete_task`),
  `approvals.decided` (`approve_request`, `reject_request`, the expiry
  paths; attrs `decision`), `flows.run_finished` (engine run end; attrs
  `status`), `harness.implementation_finished` (terminal transitions;
  attrs `status`), `nodes.came_online` (`record_hello`, i.e. a new node
  session — **online only in v1**; "went offline" has no emit point,
  offline being the expiry of the presence key, and is deferred).
- Handlers may only do bookkeeping writes through `queryset.update()`; an
  emit inside an unattended context (a flow run) dispatches the same way.
  Flow event triggers on top of this stay **deferred** (they need
  ADR-019's event-depth rules).

### D6 — Standing intents (event-scoped, TTL, notice only)
- App `intents`, model `StandingIntent` (workspace, `created_by`, `label`
  ≤ 120 — owner-confirmed text, checked by `core.probes.validate_label`,
  `event_kind` from D5's kinds, `subject` opaque id or "" = any,
  `condition` from the kind's closed set (e.g. `status=failed`,
  `decision=approved`), `expires_at` (default
  `INTENTS_DEFAULT_TTL_HOURS` 168, max 720), `status`
  active/fired/expired/cancelled, `fired_at`, `deleted_at` (ADR-009
  trash); one-shot in v1). At most `INTENTS_MAX_ACTIVE` (20) per
  workspace. `save()` raises inside an unattended context ("cron cannot
  create cron": no flow, curator or job creates an intent).
- **Creating.** (a) `/journey` form (owner, web): pick the kind, then the
  subject from that kind's `core.events` `subjects(workspace, actor)`
  (open tasks, pending cards, running harness jobs, the owner's flows,
  nodes — each list built by its owning app, so neither `intents` nor
  `journey` imports those apps). `intents.services.create_intent` calls
  the kind's `validate` for every subject from any path (form, draft
  card) and refuses `subject_invalid`. (b) Chat: a new router intent
  `standing_intent` → one `intents.draft` call (tier cheap, a new
  `intents` `AIBudget` row, `AI_BUDGET_INTENTS_MONTHLY_USD` 1, strict
  JSON; the candidates are the same `subjects()` lists, the model only
  picks) → a draft card confirmed on web like the task draft
  (`draft_message_id`). Confirm-class (in-app, reversible, no effects): no
  `ApprovalRequest`. Voice turns may draft (confirmed on web); channel
  turns may not.
- **Firing.** The `intents` handler for each kind marks matching active,
  unexpired intents `fired` (`update()`, one query). It does nothing else:
  no message, no tool, no card, no model call.
- **Notice.** A probe `intents.fired` (notice kind, link `/journey`, new
  `LINK_PATTERNS` entries `/journey` and `/journey/<id>`) reports intents
  fired in the last 24 h, keyed by intent id, labelled "Haber: <label>";
  the owner-enabled heartbeat turns each new key into one notice
  (`_notify_delta`). No new notice writer. With the heartbeat disabled
  the intent still shows fired on `/journey` (preflight warns).
- **Expiry.** Beat `intents.tasks.expire` (hourly): past `expires_at` →
  `expired`, no notice. Trashed intents are purged after
  `TRASH_RETENTION_DAYS` by the same beat; `purge_trash` gains an
  `intent_ids` key for an explicit early purge (gate-class, ADR-009).
- **Not in v1:** GitHub PR merge and other connector events (need
  app-event polling, Phase 15 D6), repeating intents, intents with
  effects (a reminder message, a flow start) — an effect would need its own
  ADR.

### D7 — Journey (`/journey`)
- `GET /api/v1/journey?kind=&before=` (owner, web; cursor by time, page
  50): one timeline of approved skill versions (origin and proposer —
  owner, upload, curator, playbook, experience, learn), approved memories
  (learned and owner-made), approved learned facts and standing intents
  (created/fired/expired), each `{kind, id, title, happened_at, event,
  origin, link, state}`. Titles are owner text or approved text only.
  `for_actor()` everywhere; personal-workspace items never appear in a
  company workspace's journey. Memories with `Sensitivity.PRIVATE` and
  privacy-locked rows are **excluded** (managed on `/memory` only); items
  whose source conversation is `personal_data` are listed with a "kişisel"
  badge and their title only, never content.
- **Actions delegate to the owning services**, one item at a time, each
  with an AlertDialog naming the item: skill → edit (the `/skills`
  editor: a new version, approved like any other) or forget = `archive_
  skill` (restorable; skills are never deleted); memory → `edit_memory` /
  `forget_memory` (archive, restorable); fact → `edit_fact` / `trash_fact`
  / `restore_fact`; intent → edit label/TTL, cancel (trash, restorable
  for `TRASH_RETENTION_DAYS`). No bulk forget, no hard delete from
  Journey (permanent purge stays the gated trash view).
- UI: `frontend/src/app/(shell)/journey/page.tsx` with kind chips, a
  search box over titles, and links to `/skills/<id>`, `/memory`, the
  fact, the intent.

### D8 — ADR, settings, preflight
- **ADR-022 (Proposed)** "Learning loop v2": the scanner with no override
  and scan-before-insert for every proposer (amends ADR-016 decision 4);
  experience proposals as a third unattended proposer with its allowed
  purpose; knowledge skills' references as untrusted data even after
  approval (amends ADR-016 decision 4, applies ADR-021 decisions 1/5 to
  learning, and **amends ADR-021 decision 5** to allow storing an
  owner-typed URL's display form in `SkillLearnJob` and version
  provenance); trust of learned references derived from `origin=learn`;
  `core.events` with subject callbacks; standing intents as a
  notice-only standing rule (confirm-class under ADR-008/009). Written by branch 1; branches 2,
  3, 5 amend it in the branch that lands each mechanism.
- New settings in `.env.example` with safe defaults (all named above);
  prompts `friday_skills_propose`, `friday_skills_learn`,
  `friday_intents_draft` seeded by `ai_core` migrations (`0017`+, the
  `0012` pattern: never touch owner-edited rows; a test keeps the text equal
  to `seed_ai_defaults`); every new purpose tiered and classified
  `COMPRESSION_BYPASS` (strictly parsed answers).
- Preflight (`ops/preflight.py`): `skills_ai` and `skills_beat` extended to
  the new purposes/tasks (review, learn, scan, prune); `skills_scan` (every
  usable current version's latest scan under the current
  `SCANNER_VERSION` is not `dangerous`; a missing scan is computed in
  memory, read-only, and reported WARN "scan beat behind"); `skills_learning` (last 14 days:
  approved / decided for experience + learn proposals — informational WARN
  under 50 % once ≥ 6 are decided; the go/no-go number); `intents`
  (expire beat scheduled; active intents with the heartbeat schedule off →
  WARN "owner step"); `events_registry` (every registered kind has
  `subjects`/`validate` callbacks and at least one subscriber, else WARN).

## Branches (in order; each reviewed by an independent Sonnet reviewer,
APPROVE before merge into `integ/phase-13`)
1. `feat/p18-skill-scanner` — D2 + ADR-022 (Proposed): `skills.scanner`,
   `ParsedSkill.scan` at the parse layer, the pre-insert check in
   `create_version`, `SkillVersionScan`, acknowledgement on approve and
   `edit_and_approve`, matcher and forced-selection skip, the
   `scan_usable` beat, import normalisation, `/skills` findings UI,
   preflight `skills_scan`. Lands first: every later proposer relies on it.
2. `feat/p18-experience-proposals` — D3: `ExperienceSource`,
   `ExperienceReviewRun`, `assistant.experience` collector,
   `skills.propose` purpose/prompt/budget, review beat, `experience`
   proposer, diff view for patches, `prune` beat and
   `forget_experience` on private-mark.
3. `feat/p18-learn` — D4: `/öğren` prefix, `result_max_chars`,
   `SkillLearnJob`, "Dosyadan öğren", `skills.learn` purpose/prompt/budget,
   origin-derived untrusted reference rendering, third-party scanner
   rules.
4. `feat/p18-events` — D5: `core.events`, the five kinds with their emit
   points and `subjects`/`validate` callbacks, contract tests (no consumer
   yet besides a test subscriber).
5. `feat/p18-standing-intents` — D6: `intents` app, router intent and
   `intents.draft`, draft card, handlers, probe, expiry beat, trash and
   `purge_trash` key (+ the import-linter list updates, D1), preflight
   `intents`.
6. `feat/p18-journey` — D7: `journey` app, API, `/journey` page, intent
   form.
7. `chore/p18-closeout` — e2e `ops/tests/test_learning_v2_e2e.py`, the
   scanner corpus (D2 known-bad and known-good fixtures), runbook
   `docs/runbooks/learning-v2.md` (owner steps: enable the heartbeat, the
   `web` binding for `/öğren`, how to read findings), preflight rows
   `skills_learning` and `events_registry`, v2 plan §G.

## Tests (every branch)
- **Permission matrix (role × endpoint)** for every new API: skill upload
  and approve with scans, learn upload, journey list and each action,
  intent create/edit/cancel — owner, member, viewer of a company
  workspace, outsider, anonymous, each PAT kind (all refused but the owner's
  web session), and channel/voice refusals where stated.
- **Scope:** journey, intents and experience sources never cross a
  workspace; a private conversation is never recorded; personal sources
  use personal-data providers only.
- **Scanner:** each dangerous rule has positive and negative fixtures
  (ClawHub-style exfiltration, tag characters, bidi, zero-width, base64
  blobs, injection markers inside a reference); no endpoint, setting or
  role inserts a dangerous version, and a dangerous upload leaves **no**
  `InstructionSkill` row either; invisible characters are caught on raw
  text at ingest and stored text has none; owner-typed and
  `edit_and_approve` text is scanned, a warn edit returns
  `scan_unacknowledged` with the new ids; a rule bump is picked up by the
  beat; the matcher and a forced `/skill` skip a dangerous current version
  and the hot path never scans; emoji ZWJ sequences pass. False-positive
  budget: every existing skill fixture stays `clean` or `warn`, and the
  web-page fixtures get their expected learn verdicts.
- **Untrusted content:** `/öğren` refuses a URL not in the owner's message
  and any page-listed link; fetched text reaches the model fenced; a page
  saying "approve this" creates nothing approved; knowledge references
  render as untrusted data after approval, and still do after an owner
  edit or a machine patch removes `friday-kind`; the learn path's 40 000
  chars never reach a chat completion and use only `text`; experience
  records hold no assistant reply or tool output; an owner message with a
  pasted injection yields at most a `pending` version, and a verbatim copy
  is dropped.
- **Unattended:** the review and learn runs may call only their purpose;
  any other effect (a memory, a task, an approval, another purpose, an
  owner skill decision, an intent) is denied and recorded; intents cannot be
  created inside a run.
- **Budgets / ModelUsage:** every call writes one row (mocked gateway — no
  real LLM in CI, rule 5); budget refusal skips cleanly; caps (daily runs,
  pending proposals, learn jobs, active intents) hold.
- **Events:** a handler exception never breaks the emitter; dispatch only
  after commit (a rolled-back completion fires nothing); an intent fires
  once and produces exactly one notice through the probe; an expired or
  cancelled intent never fires.
- **Trash:** forget from Journey is reversible for every kind; nothing
  hard-deletes outside `purge_trash` and the retention prunes; Journey
  never lists a private memory.
- **Retention:** sources older than 30 days and learn text older than 24 h
  are pruned; marking a conversation private removes its sources.
- **Intent subjects:** the form lists only `subjects()` of the actor's
  workspace; a forged subject id (another workspace, a deleted task) is
  `subject_invalid`.
- **Network guard:** tests never reach the web (`web_fetch` faked).
- `uv run ruff check . && uv run ruff format --check . && uv run
  lint-imports && uv run pytest` and `vitest` green before each merge
  (each parallel run with its own `DJANGO_TEST_DATABASE_NAME`).

## Deferred
Flow runs as experience; channel/voice experience; company-workspace
learning; skill import from a URL, a registry or with scripts (v2-d5:
rejected, not deferred); PDF/HTML/directory learning; GitHub PR merge and
other connector events for intents (app-event polling); repeating intents
and intents with effects; `nodes` "went offline" events; flow event
triggers on `core.events`; semantic
dedup of proposals against existing skills; Journey export.

## Go / no-go (owner)
Over two weeks: ≥ 50 % of experience + learn proposals approved (≥ 6
decided, `skills_learning`); zero dangerous versions inserted (audit +
`SkillVersionScan`); at least three standing intents fired correctly, each
producing exactly one notice and no other effect; one forget and one
restore done from `/journey`. Enabling the heartbeat and the `web` binding
is the owner's step.

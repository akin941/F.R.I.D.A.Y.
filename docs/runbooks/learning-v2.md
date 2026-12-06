# Runbook — Learning loop v2 (Phase 18, ADR-022)

Phase 18 is complete (2026-12-06). Friday can now propose a skill from the
way you work in chat, build a knowledge skill from a page or a file you
name (`/öğren`), refuse a dangerous skill text before it is stored,
remember "tell me when X happens" as a standing intent, and show
everything it learned on one timeline (`/journey`). This runbook covers the
owner steps, budgets, reading scanner findings, the journey, retention, the
preflight rows and the residual risks.

> **Phase 19 (ADR-023):** `make preflight` / `manage.py preflight` now
> calls only local and fake provider rows; every cloud provider row prints
> `WARN  provider:<name>  owner step: cloud call skipped` (never a go/no-go
> failure). A step below that needs a cloud row's PASS runs
> `make preflight-owner` (owner only, on a terminal: `FRIDAY_OWNER_PROBE=1`
> plus a typed `yes`).

The rules Phase 18 keeps (ADR-022):

- **Nothing learned is used until you approve that exact version on the
  web.** The experience review, the learn job and the curator can only
  *propose*: a `pending` version on `/skills`. No run approves, activates
  or archives anything.
- **A dangerous skill text is never stored, by anyone.** The static
  scanner runs on every path (your editor, upload, curator, playbook,
  experience, learn) before any row is inserted. There is no override,
  setting or role that stores a dangerous version; you rewrite the text.
- **A page stays data.** A knowledge skill's references (the page or file
  text, split verbatim into `references/part-NN.md`) are rendered to the
  model as `<skill_reference … untrusted="true">` forever, even after you
  approve the skill. Only the short index the model wrote becomes trusted
  instructions when you approve it. A learned skill is never attached to a
  coding-agent (harness) job.
- **A standing intent can only produce a notice.** It fires once, makes no
  model call, sends no message, creates no card or task.
- **Every model call** (`skills.propose`, `skills.learn`, `intents.draft`)
  goes through the gateway with a `ModelUsage` row, a purpose and a budget.

## Owner steps at a glance

| Feature | What you turn on | Where | Without it |
|---|---|---|---|
| Skill proposals from experience | nothing (the collector and the daily review are on the worker beat) | — | — |
| `/öğren <url>` | the **Web** binding (Phase 17) | `/connectors` → **Web** | the reply says where to enable it; nothing is fetched |
| "Dosyadan öğren" (`.md` / `.txt`) | nothing | `/skills` → **Dosyadan öğren** | — |
| Standing intent notices | the **heartbeat** schedule | `/today` → heartbeat (15/30/60/120 min) | intents still fire and show *fired* on `/journey`, but no notice reaches the bell (preflight `intents` WARNs) |
| Reviewing proposals and scans | — | `/skills` (pending versions, findings, "Uyarıları okudum") | proposals wait (pending cap 3 per proposer) |
| Journey | — | `/journey` | — |

After any change: `make preflight` and read the `skills`, `intents` and
`events` groups ([preflight rows](#preflight-rows)).

## Skill proposals from experience (D3)

- **What is recorded.** Every 15 minutes the collector looks at your own
  web conversations in your personal workspace that have been idle for 30
  minutes and had at least two tool/read/delegate turns. Each becomes one
  bounded `ExperienceSource`: your own messages (scrubbed, ≤ 4000 chars),
  a Friday-made step list (intent, tool name, read source — never tool
  output, never Friday's replies) and the skills used.
- **Never recorded:** a conversation you marked private (marking it
  private later deletes its unconsumed source), voice-only or channel
  conversations, company workspaces, conversations someone else started.
- **The review** runs daily at 04:55 for a workspace with at least two
  unused sources: one `skills.propose` call over at most eight sources. It
  may propose a new skill (citing ≥ 2 sources) or a patch to a skill you
  used in a cited source; anything that copies ≥ 40 characters of your own
  text verbatim, fails the parser or the scanner, or exceeds the pending
  cap is dropped and counted. A patch shows on `/skills` as a diff.
- The `skills.proposals` notice says "Beceri: yeni beceri" — the model's
  name for a skill never reaches a notice.

## `/öğren` — knowledge skills (D4)

- **From a page:** `/öğren <url> [<url> <url>]` (alias `/learn`) in the
  **web** chat, at most three URLs, each written by you in that message.
  A link a page listed is not learnable (ADR-021 rule (b) is not used).
  The turn makes no chat completion: it reads the pages through `web_fetch`
  (binding, rate limit, SSRF guard and `connector.read` audit unchanged),
  stores the extracted text in a learn job and answers "Okudum; beceri
  taslağı hazır olunca /skills'te onayına sunacağım."
- **From a file:** `/skills` → **Dosyadan öğren**, one UTF-8 `.md` or
  `.txt` up to 1 MB. No PDF, HTML or directory in v1.
- **Voice and channel turns** (Telegram, Discord, Slack, Signal, email)
  answer "Bunu web'den yaz." and read nothing.
- The job splits the text at headings into ≤ 10 verbatim reference files
  of ≤ 6000 chars, makes one `skills.learn` call for the index (name,
  description, which reference covers what) and proposes a `pending`
  version. At most `SKILLS_LEARN_PER_DAY` (5) jobs a day; the job's outcome
  shows on `/skills`.
- **Editing a learned skill:** you edit the index; the references are
  inherited verbatim (a changed source is a new `/öğren`). Whatever you
  edit, the references stay untrusted — trust is decided from the skill's
  origin, not from its metadata.

## Reviewing a proposal and its scanner findings (D2)

Every version shows the scanner's verdict on `/skills/<id>`:

- **clean** — Approve as usual.
- **warn** — the findings are listed (file:line, the rule in Friday's
  words, an escaped excerpt; invisible characters shown as `U+XXXX`).
  Read them, tick **Uyarıları okudum**, then Approve. Approving without the
  tick is refused (`skill.scan_unacknowledged`). Typical warnings: shell
  code blocks, package installs, `sudo`, URLs (listed by host), HTML
  comments, credential words without an access pattern, mixed-script
  names, foreign front-matter keys dropped on upload; for a knowledge
  skill's references also `third_party_injection_text` (a page quoting
  "ignore previous instructions") and `invisible_stripped`.
- **dangerous** — nothing was stored. An upload or editor save answers 422
  `skill.scan_dangerous` with the findings; a machine proposal is dropped
  and counted (`scan_dangerous`). Rules: `exfiltration`,
  `credential_access`, `destructive`, `pipe_to_shell`, `invisible_unicode`
  (at ingest), `injection_marker`, `encoded_blob`, `oversized`. Rewrite the
  text; there is no override.
- **Edit and approve** with a `warn` result stores your edit as a pending
  version and asks for the tick once more (no retyping).
- **Rule changes** reach existing skills through the daily 04:05
  `skills.tasks.scan_usable` beat. An active skill whose latest scan is
  `dangerous` is skipped by every turn (the matcher and a forced
  `/skill <name>`, which says the skill is blocked); archive it or approve
  a clean edit.

## Standing intents (D6)

- **Create:** say "… olunca haber ver" / "tell me when …" in the web chat
  (one `intents.draft` call; the card is confirmed on the web, once), or
  use the form on `/journey` (pick the kind, then the subject from the
  owning app's list). Voice turns may draft (confirm on the web); channel
  turns may not.
- **Kinds in v1:** `tasks.completed`, `approvals.decided`,
  `flows.run_finished`, `harness.implementation_finished`,
  `nodes.came_online` (online only).
- **Limits:** one-shot; TTL default 168 h, max 720 h
  (`INTENTS_DEFAULT_TTL_HOURS`, `INTENTS_MAX_TTL_HOURS`); at most 20 active
  (`INTENTS_MAX_ACTIVE`). Nothing unattended (a flow, the curator, a job)
  can create an intent.
- **Delivery:** with the heartbeat on, each fired intent becomes exactly
  one notice "Haber: <your label>" linking `/journey/<id>`. The first
  heartbeat run after enabling records a baseline and notifies nothing.
  With the heartbeat off or paused, the intent still shows *fired* on
  `/journey` and preflight `intents` WARNs.
- **Expiry:** the hourly `intents.tasks.expire` beat marks intents past
  their TTL `expired` (no notice).

## Journey (D7)

`/journey` is one timeline (newest first, kind chips, title search) of
approved skill versions (with origin: owner, upload, curator, playbook,
experience, learn), approved memories, approved learned facts and standing
intents (created / fired / expired). Titles only, never content. Private
and privacy-locked memories never appear (manage them on `/memory`); items
from a `personal_data` conversation carry a "kişisel" badge.

Every action is one item at a time, behind a dialog naming it, and
delegates to the owning service — all reversible:

| Kind | Edit | Forget | Restore |
|---|---|---|---|
| Skill | in the `/skills` editor (a new version, approved like any other) | archive | restore |
| Memory | `edit_memory` | archive (forgotten) | restore |
| Fact | `edit_fact` (a new fact version) | trash | restore within `TRASH_RETENTION_DAYS` |
| Intent | label / TTL | cancel = trash | restore within `TRASH_RETENTION_DAYS` |

No bulk forget and no hard delete from `/journey`. Permanent removal stays
the gate-class `purge_trash` on the trash view (an approval card; intents
via its `intent_ids` key).

## Budgets

| Budget row | Purposes | Default | Setting |
|---|---|---|---|
| `skills` (shared, monthly) | every `skills.*` purpose | 5 USD | `AI_BUDGET_SKILLS_MONTHLY_USD` |
| `skills_propose_daily` | `skills.propose` | 0.3 USD | `AI_BUDGET_SKILLS_PROPOSE_DAILY_USD` |
| `skills_learn_daily` | `skills.learn` | 0.3 USD | `AI_BUDGET_SKILLS_LEARN_DAILY_USD` |
| `intents` (monthly) | `intents.draft` | 1 USD | `AI_BUDGET_INTENTS_MONTHLY_USD` |

A budget refusal skips cleanly (no proposal, no draft; the refusal is a
`ModelUsage` row with `budget_exceeded`). Personal sources and personal
workspaces use personal-data providers only. Defaults are in
`.env.example` / `deploy/docker/.env.example`; the rows are seeded by the
`ai_core` 0017–0019 migrations, which never touch a row you edited.

## Retention

| What | Kept | Removed by |
|---|---|---|
| Experience sources | 30 days (`SKILLS_EXPERIENCE_RETENTION_DAYS`) | daily `skills.tasks.prune` (05:20); a private-mark deletes unconsumed ones at once (consumed ones keep ids and counts, the text is blanked) |
| Learn job source text | until the job ends, at most 24 h (`SKILLS_LEARN_TEXT_RETENTION_HOURS`) | the job itself / `skills.tasks.prune` |
| Learned URLs | the display form, fetch time and text sha256 in the job and the version's provenance (ADR-022 amends ADR-021 decision 5 for this owner-typed case) | kept with the (immutable) version |
| Skill versions and scans | forever (versions are immutable; skills are archived, never deleted) | — |
| Trashed intents and facts | `TRASH_RETENTION_DAYS` (30) | intents: the hourly `intents.tasks.expire` beat; facts: the existing trash prune; earlier only through `purge_trash` |
| Fired / expired intents | until you forget them | — |

## Preflight rows

`make preflight`, groups `skills`, `intents` and `events`. Read-only: no
model call, nothing stored. Details carry purposes, budget names, skill
names, kind names, counts and closed codes — never a body, an excerpt or an
intent label.

| Row | PASS | WARN | FAIL |
|---|---|---|---|
| `skills_ai` | every skills purpose (`match`, `curate`, `playbook_distill`, `propose`, `learn`) tiered, budgeted and with its prompt | — | a tier, budget or prompt missing (`make migrate`) |
| `skills_beat` | curator, distiller, scan, experience collector, review and prune on the worker beat | — | an entry missing or slower |
| `skills_parser` | every usable skill passes the current SKILL.md parser | — | a usable skill fails it (archive or re-approve), named with its code |
| `skills_scan` | every usable current version's scan under the current scanner version is not dangerous | scan beat behind: a missing scan computed in memory, none dangerous | a usable skill is dangerous (skipped by every turn; archive or approve a clean edit) |
| `skills_learning` | the go/no-go share: "A of D experience/learn proposal(s) accepted" over the last 14 days (accepted = approved, or approved after your edit); always PASS under 6 decided | under 50 % with ≥ 6 decided (informational, never a FAIL) | — |
| `intents_beat` | the hourly expiry/trash purge is on the worker beat | — | missing |
| `intents_ai` | `intents.draft` tiered, budgeted, with its prompt | — | a tier, budget or prompt missing |
| `intents` | no active intent, or every workspace with active intents has the heartbeat on | owner step: the heartbeat is off or paused, so active intents fire without a notice | — |
| `events_registry` | every v1 event kind registered with its `subjects`/`validate` callbacks and a subscriber | a v1 kind not registered, a kind without callbacks or without a subscriber (an intent on it could not be created or would never fire) | — |

## Go / no-go (owner, two weeks)

- ≥ 50 % of experience + learn proposals accepted with ≥ 6 decided
  (`skills_learning`).
- Zero dangerous versions inserted (the `skills.version.scan_refused` audit rows
  show what was refused; `SkillVersionScan` holds no `dangerous` verdict
  for an approved version — `skills_scan` PASS).
- At least three standing intents fired correctly, each producing exactly
  one notice and no other effect.
- One forget and one restore done from `/journey`.

Enabling the heartbeat and the `web` binding is your step.

The closeout e2e (`backend/ops/tests/test_learning_v2_e2e.py`, fakes only,
no network, no real model) covers the same journey in CI: two finished
chats → collector → daily review → a `pending` version → its `warn` scan
shown and acknowledged → approved; `/öğren` through the fake web → a
pending knowledge skill a page's "approve this" did not approve → its
references render untrusted in a chat turn → never attachable to a harness
job; a dangerous upload inserting nothing; a chat-drafted intent →
confirmed → fired once by a task completion → one heartbeat notice →
*fired* on `/journey`; forget and restore of every kind; and the negatives
(another workspace, a private conversation, a channel `/öğren`, an MCP
client) — with every gateway completion's `ModelUsage` row checked.

## Residual risks (summary; full text in ADR-022)

- **Static rules have false positives and blind spots.** A README with
  `curl … | sh` is refused (no override by design); a cleverly phrased
  instruction that matches no rule passes as `clean`/`warn`. The scanner is
  a floor; your review of each version is the real gate.
- **An approved index is trusted text.** The model writes it from the page;
  a page can steer what the index says. You approve exactly that text; the
  page itself never becomes instructions.
- **Untrusted references still reach the model** (fenced, marked as data):
  a prompt-injection on the page is shown to the model as quoted data, the
  same exposure as any `web_fetch` result.
- **Your own messages may carry pasted third-party text** into an
  experience source; it can at most shape a `pending` proposal, and a
  verbatim copy is dropped.
- **The learned URL's display form is stored** (ADR-021 decision 5 amended
  for this owner-typed case only).
- **Notices depend on the heartbeat**; with it off, a fired intent is
  silent except on `/journey`.
- **The `skills_learning` measure** counts an approved owner edit of a
  proposal as accepted; a proposal superseded by a newer machine proposal
  is not counted.

## Deferred (brief)

Flow runs as experience; channel/voice experience; company-workspace
learning; PDF/HTML/directory learning; GitHub PR merge and other connector
events for intents (app-event polling); repeating intents and intents with
effects; `nodes` "went offline" events; flow event triggers on
`core.events`; semantic dedup of proposals against existing skills;
Journey export. Rejected, not deferred (v2-d5): skill import from a URL, a
registry or with scripts.

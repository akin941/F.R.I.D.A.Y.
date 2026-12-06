# ADR-022: Learning Loop v2 — Skill Scanner, Learned Skills and Standing Intents

## Status
Proposed 2026-12-05 — drafted with Phase 18 branch 1
(`feat/p18-skill-scanner`) from the reviewed brief
(`docs/prompts/phase-18-learning-v2/brief.md`, owner decision v2-d5 "no
skill marketplace, no auto-install — local file import with a scanner and
per-version approval"). This first version records **decision 1** (the
static scanner, D2) in full, and fixes decisions 2–5 as the brief states
them so the later branches have one place to amend: branch 2
(`feat/p18-experience-proposals`) lands decision 2, branch 3
(`feat/p18-learn`) decisions 3 and 4 (including the ADR-021 amendment
below), branch 4 (`feat/p18-events`) and branch 5
(`feat/p18-standing-intents`) decision 5. Each of those branches records
"as landed" notes and deviations here. Becomes Accepted on the owner's
review after the Phase 18 closeout.

**Amends ADR-016 decision 4** (instruction skills: scan before any insert,
no override; learned references stay untrusted data after approval) and
**ADR-021 decision 5** (an owner-typed URL's display form may be stored for
the learn path). Builds on ADR-001, ADR-003, ADR-004, ADR-008/009 and
ADR-016 decision 1 (unattended runs are deny-by-default).

## Context
ADR-016 made skills text that grants no capability and put every version
behind the owner's per-hash approval. That keeps a skill from widening what
Friday *may* do, but nothing looked at what a skill's text *says*: a
`SKILL.md` that tells the model to `curl` the owner's credentials to a
collector, to pipe a download into a shell, or to "ignore previous
instructions" could reach the approval card looking like any other text —
and the parser silently stripped invisible characters (tag characters,
bidi overrides) before the owner ever saw them, so a hidden payload simply
disappeared from view instead of being shown. Phase 18 adds three new ways
text enters the skill store (experience proposals, `/öğren` knowledge
skills from a page or file, and foreign SKILL.md imports with extra keys),
which makes a content check before any insert a precondition.

## Decision
1. **A static scanner runs on every skill text, before any insert, with no
   override** (branch 1, D2).
   - `skills.scanner.scan(files, *, raw)` is pure (standard library `re` /
     `unicodedata` only; no network, no model, no Django), deterministic and
     bounded. It returns `clean | warn | dangerous` and findings `{rule,
     severity, file, line, excerpt}` (excerpt ≤ 80 chars, invisible
     characters shown as `U+XXXX`, escaped on render). `SCANNER_VERSION` is
     bumped with every rule change.
   - **Dangerous** (closed rule ids): `exfiltration`, `credential_access`,
     `destructive`, `pipe_to_shell`, `invisible_unicode` (a closed set — tag
     characters, bidi controls, zero-width space/non-joiner, word joiner and
     invisible operators, a BOM after position 0, the Mongolian vowel
     separator, and a ZWJ outside an emoji ZWJ sequence), `injection_marker`,
     `encoded_blob` (a ≥ 512-char base64/hex run or a ≥ 4000-char line) and
     `oversized` (> `SKILLS_SCAN_MAX_LINES` lines in one file).
   - **Warn** (shown on the card; approval needs an acknowledgement): shell
     code blocks, package installs, `sudo`, URLs (listed by host), hidden
     markdown, credential words without an access pattern, mixed-script
     names/descriptions, foreign front-matter keys dropped on upload, and
     `hidden_character` — any other format, control, private-use or
     unassigned character the parser strips (soft hyphen, NUL/ESC, U+2065,
     U+206A–206F, U+0600–0605, …): reported, never silently removed.
   - **No hiding in what is stored** (review fix). Each file is scanned in
     up to three copies and the worst verdict wins: the text as received;
     at ingest, the text exactly as the parser will store it (one stripping
     function shared by the parser and the scanner), so a stripped
     character inside `cu­rl … | sh` or `ig­nore previous instructions`
     hides nothing; and a folded copy (NFKC, a small Cyrillic/Greek
     confusables map, casefold) for the dangerous rules only, so fullwidth
     (`ｃｕｒｌ … | ｓｈ`), upper-case (`| SH`) and homoglyph (`ignоre`)
     variants are caught. Continued lines (a trailing `\`, `|`, `&&` or
     `||`) are joined first. A plain Markdown table row's unescaped `|` are
     cell borders, not pipes (GFM escapes a pipe in a cell as `\|`) — but
     never inside a fenced code block, and never for a row that fetches
     anything (a network command or `$(`): such a row is read as shell. A
     table row is never joined with a following table row (a tool-listing
     table is not one command), but a `|`-led line that is no table row
     (`| sh`, `|sh`: no cell text between two pipes) is the rest of the
     pipe above it and joins (scanner v2); and decoded or Python-fetched data piped
     into a shell (`base64 -d | sh`, `python -c "…urllib…" | sh`) is
     dangerous on any line, a table row included. The
     line-anchored `shutdown/reboot` rule does not run on the folded copy
     ("Reboot the router." is prose).
   - **Linear time** (review fix). "A, then B later on the line" rules are
     two searches (the first A, then B after it) with no window to pad past;
     whitespace after a literal is unbounded (each run is read from one
     start); the remaining windows are bounded; wide patterns run only when
     the line holds one of their literal needles;
     a logical line of ≥ 4000 chars is `encoded_blob` and runs nothing else;
     a file over the line cap is `oversized` and runs nothing else; more
     than 1.2 M chars in one scan runs no rule; and the parser refuses an
     over-long SKILL.md (`body_too_large`) or reference before scanning.
     Pinned by a timing test (200 k-char adversarial inputs, < 1 s each).
   - **Where.** At the parse layer: `skill_md.parse_skill_md` and the zip
     reader scan the decoded text **before** `strip_invisible` and carry the
     report on `ParsedSkill.scan`. Every proposer reaches
     `skills.services.create_version` with a `ParsedSkill`, and
     `create_version` checks the report as its **first** statement, before
     the skill row lookup/create: a dangerous report inserts nothing (no
     skill, no version, no scan row). An owner path answers 422
     `skill.scan_dangerous` with the findings; a machine proposal is dropped
     and counted (`scan_dangerous`); both write an audit row
     `skills.version.scan_refused` with rule ids and counts only. There is
     no flag, setting, role or endpoint that inserts a dangerous version,
     and owner-typed text is scanned like any other (the owner rewrites it).
   - **Storage.** Versions are immutable, so a scan is its own append-only
     row (`SkillVersionScan`: version, `scanner_version`, verdict, findings),
     one per (version, `scanner_version`), written with the version in the
     same transaction. Invisible characters are therefore caught only at
     ingest; stored text is already stripped and every re-scan
     (`raw=False`) runs the other rules on it.
   - **Acknowledgement.** Approving a `warn` version needs
     `acknowledged_scan` = the id of the scan the owner was shown; a
     missing or stale id is 409 `skill.scan_unacknowledged`. Before
     approving, a version with no scan under the current rules is re-scanned
     and the row stored (committed even when the approval is then refused);
     `dangerous` refuses. `edit_and_approve` scans the edit first: clean →
     inserted and approved in one step; warn → the new version is inserted
     `pending` with its scan, the transaction commits, and the call answers
     409 with the new version and scan ids (one more click, no retyping);
     dangerous → 422, nothing inserted.
   - **Rule bumps.** No migration rewrites versions. The daily
     `skills.tasks.scan_usable` beat (04:05) writes a scan for every usable
     current version lacking one under the current `SCANNER_VERSION`; the
     preflight row `skills_scan` computes missing ones read-only (WARN "scan
     beat behind") and FAILs on a dangerous one. **The chat hot path never
     scans**: it reads the latest stored scan; a version whose latest scan
     is dangerous is skipped by the matcher and by a forced `/skill <name>`
     (which answers a Friday template linking `/skills/<id>`), and is never
     mounted into a harness job. A missing scan does not block. The skill
     stays active until the owner archives it or approves a clean edit.
   - **Import normalisation** (upload only): the closed foreign keys
     `version, tags, author, homepage, repository, keywords, category,
     emoji` are dropped with a `foreign_key_dropped` warning; permission
     keys stay `permission_key_refused`; scripts in a bundle stay
     `host_execution_refused`. Still file or zip only: no URL import, no
     registry, no auto-update (v2-d5).
   - **Third-party text.** For reference files the learn path builds from a
     page or document (decision 3), `invisible_unicode` hits are stripped and
     reported as `invisible_stripped` (warn) and `injection_marker` hits are
     `third_party_injection_text` (warn); `exfiltration`,
     `credential_access`, `destructive`, `pipe_to_shell` and `encoded_blob`
     stay dangerous everywhere, and every `SKILL.md` body keeps the full
     dangerous set. The scanner and the parser already take the
     third-party set (`third_party` / `third_party_refs`); branch 3 wires
     the learn proposer to it.
   - **Known gap — the playbook proposer.** `skills.ports.
     record_playbook_source` strips invisible characters from a job's goal,
     test command and context text when the source is recorded (Phase 12
     D17), before any proposal exists; a playbook SKILL.md built from them
     therefore reaches the scanner already normalised, and such characters
     are dropped silently there rather than reported. The scan of the
     resulting text (all copies above) still runs, so nothing they hid can
     be stored; only the report of the characters themselves is lost.
2. **Experience proposals are a third unattended proposer** (branch 2, D3):
   one `skills.propose` gateway call per review run under
   `unattended_run(allowed_purposes={"skills.propose"})`, input bounded and
   fenced as data (owner messages scrubbed, never tool output or assistant
   replies), output only `pending` versions through `skills.ports` with the
   scan above; nothing is approved, activated or archived by the run.
   **As landed** (`feat/p18-experience-proposals`): `assistant.experience`
   (beat every 15 min, no model call) hands `skills.ports.record_experience`
   one `ExperienceSource` per idle, owner-made, non-private personal web/CLI
   conversation with >= 2 tool/read/delegate turns -- the owner's scrubbed
   words (<= 4000 chars) and Friday-made step tokens, never a reply or tool
   output; `mark_conversation_private` calls `forget_experience` (unconsumed
   deleted, consumed blanked). `skills.tasks.review_experience` (04:55) makes
   the one call per workspace and day (`ExperienceReviewRun`), sources fenced
   with no raw `<`/`>`; `skills.tasks.prune` deletes sources after 30 days.
   Drops are closed tokens, including `verbatim_copy` (a >= 40-char run of
   the body or description shared with any source's owner text after NFKC,
   casefold, Turkish i-folding and whitespace collapse). A machine patch is
   text only: code inherits the version in use's references verbatim
   (`ports.inherited_references`) and carries its `untrusted_references`
   set forward; the `knowledge_reference_changed` check is for owner/bundle
   edits (branch 3). Deviation: a delegate's status is read from the turn's
   `agent_delegate` `PendingFollowUp`, not `agents.Agent` (`assistant` may
   not import `agents`). Import contract: `assistant` reaches experience only
   through `skills.ports`. Scanner v2 (same branch): a `|`-led line that is
   no table row joins the continued pipe above it.
3. **Knowledge skills' references stay untrusted data after approval**
   (branch 3, D4): references built by `/öğren` are deterministic verbatim
   chunks, never model-written; trust is derived in code from
   `InstructionSkill.origin == learn` (never from editable metadata), and
   such references render as `<skill_reference untrusted="true">` data even
   after the owner approves the index. Applies ADR-021 decisions 1 and 5 to
   learning: only URLs verbatim in the owner's own message (rule (a); rule
   (b) is not used).
   **Amends ADR-021 decision 5**, which kept only URL hashes: for this one
   owner-typed case, the URL's display form, fetch time and the
   extracted-text sha256 may be stored in `SkillLearnJob` (text deleted
   when the job ends or after 24 h) and in the version's provenance.
   **As landed** (`feat/p18-learn`): `/öğren <url> [<url> <url>]` (alias
   `/learn`) is parsed in `assistant.learn` before any router call; web
   text turns only (voice and channel turns answer "Bunu web'den yaz.",
   channels through `channels.pipeline`). Each URL is read through
   `run_read_tool` with a `ToolCallContext` whose `source_text` is the
   message and whose `conversation_id` is **empty** -- so rule (b) can never
   admit a URL and nothing is recorded in `WebSeenUrl` -- and whose
   `result_max_chars` (Phase 18 opt-in, <= `SKILLS_LEARN_SOURCE_MAX_CHARS`
   40 000) reaches the `web` bridge (`bridges.call_tool(context=...)` for a
   bridge with `accepts_context`, `fetch` only) where `_fit` honours it;
   `connectors.reads.perform_read` skips the 8000 cut for that opt-in only,
   returns the structured result (`text` empty) and audits the real size
   (`learn: true`). The turn takes only `structured["text"]`, makes **no**
   gateway call at all (route `skills.learn`, no memory extraction), and
   hands `{label, url, text, sha256}` to `skills.ports.start_learn`
   (owner web only, never unattended, `SKILLS_LEARN_PER_DAY` per 24 h, the
   hash re-checked). `/skills` "Dosyadan öğren" (`POST
   /api/v1/skills/learn`, UTF-8 `.md`/`.txt`, <= 1 MB, cut to 40 000 chars)
   reaches the same port; `GET` lists the jobs (never the text).
   `skills.tasks.learn` runs `skills.learn.build` under
   `unattended_run(allowed_purposes={"skills.learn"})`: references
   `references/part-NN.md` are the text split at headings (<= 10 x 6000,
   verbatim, a chunk never mixes sources); one `skills.learn` call (ai_core
   0018 prompt, shared `skills` budget + `skills_learn_daily`) sees <= 24 000
   chars JSON-escaped inside `<untrusted_source>` and answers `{name,
   description, index}`; Friday renders the SKILL.md (informational
   `friday-kind`/`friday-source`/label metadata; a taken name gets `-2`...)
   and proposes it through `ports.propose_version(proposed_by=learn,
   third_party_refs=<every reference>)`; the job's text is deleted when it
   ends, and by `skills.tasks.prune` after 24 h. Trust:
   `services.untrusted_reference_paths` returns **every** reference of an
   `origin=learn` skill (else the provenance's `untrusted_references`);
   `render_skill_block` keeps them out of `<skill>` and appends them as
   `<skill_reference source="web|file" untrusted="true">` with every `<`/`>`
   escaped, chosen by term overlap with the owner's message; the stored
   re-scan uses the third-party rules for them. An owner text edit of a
   learned skill inherits the edited version's references verbatim;
   `create_version` refuses (`skill.knowledge_reference_changed`) any
   non-learn version of a learned skill that changes or drops a learned
   reference (a bundle upload, a curator text-only patch), and a learn
   proposal never adds a version to an existing skill. **A learned skill is
   never attached to a harness implementation job**: its references are
   third-party page text a coding agent with repo write access would read
   as its own skill files, so `skills.ports.get_attachable_versions` raises
   `SkillVersionNotAttachable(..., "knowledge_skill")` for `origin=learn`;
   the request (`skill_versions`) answers 400
   `harness.knowledge_skill_not_attachable` with nothing created, a job that
   still names one fails before the agent starts
   (`knowledge_skill_refused`, nothing written), and the `/harness` skill
   picker does not offer learned skills (review fix). Deviations: the
   owner **cannot edit** a learned reference -- an owner text edit inherits
   the references verbatim and a bundle that changes or drops one is
   refused `knowledge_reference_changed` -- which is stricter than the
   brief's "the owner may edit them; they stay untrusted" (the owner edits
   the index; a changed source is a new `/öğren`); an owner-added reference
   path on a learned skill also renders untrusted (stricter than the
   brief); the learn call uses personal-data providers for a personal
   workspace (the experience rule), even for a public page.
4. **`core.events`** (branch 4, D5): an in-process registry like
   `core.probes` (no kernel-app import), dispatch on commit, each handler
   isolated and bounded; owning apps register kinds with `subjects` /
   `validate` callbacks so consumers never import them.
   **As landed** (`feat/p18-events`): `core/events.py` imports the standard
   library and `django.db.transaction` only (pinned by an AST test; the
   existing "core must stay independent of kernel apps" contract covers the
   kernel edges, so no new import-linter contract was needed);
   `CoreConfig.ready` pushes `EVENTS_HANDLER_TIMEOUT_MS` (default 2000,
   50..30000) in through `events.configure`. An `EventKind` is `name`
   (`<owner_app>.<snake>`), `owner_app`, `subjects(workspace, actor)`,
   `validate(workspace, actor, subject)`, `attrs` (`{attr: frozenset}` of
   closed tokens) and `conditions` (closed `attr=value` strings; "" = any).
   `emit(kind, *, workspace_id, subject, attrs)` checks the payload at the
   emit site (opaque subject id, exactly the declared attrs, each value from
   its closed set -- a breach raises `EventInvalid`) and registers the
   dispatch with `transaction.on_commit`: nothing on rollback, once per
   emit. Each handler runs in its own `transaction.atomic()` under a
   PostgreSQL `statement_timeout` of the budget (restored afterwards), so a
   failed handler write is rolled back alone; an exception is logged
   `events.handler_failed` with the kind, the handler's qualified name and
   the exception **class** only, and never reaches the emitter or the next
   handler; a wall-clock overrun is logged `events.handler_slow`.
   `subscribe(kind, handler, *, workspace_id=None)`: a workspace-scoped
   subscription sees only that workspace's events; a global one (the intents
   handler) receives `event.workspace_id` and must match on it in its one
   query. `list_subjects` (<= 50, entries outside the label/id contract
   dropped, a raising callback lists nothing) and `validate_subject`
   (literal `True` only; fails closed) wrap the owning apps' callbacks.
   Kinds and emit points (each emit inside the transaction of the write
   that made the change, and only when that write changed the row):
   `tasks.completed` (`complete_task`; subject task id; candidates: open
   tasks, title through `safe_label`); `approvals.decided` (`approve_request`,
   `reject_request`, the decision-time expiry backstop, `revoke_request`,
   the expiry sweep; attrs `decision` approved/rejected/expired -- a revoke
   is stored and reported as `expired`; candidates: pending cards, the
   `approvals.pending` "Onay: <tool>" label); `flows.run_finished` (the
   engine's run end, a pre-start failure, the reaper, a lost dispatch and an
   owner cancel -- the engine's end write excludes an already-cancelled run,
   so a run emits once; **subject is the flow id**, attrs `status`
   succeeded/failed/cancelled; candidates: the workspace's live flows by
   name); `harness.implementation_finished` (all twelve terminal writes in
   `harness.services` / `harness.implementation_execution`, each fenced on
   the previous status, pinned by a structural test; attrs `status`;
   candidates: unfinished jobs labelled "Uygulama: <repo name>", never the
   goal); `nodes.came_online` (`record_hello`, i.e. an accepted `hello`;
   candidates: the actor's own nodes labelled "Cihaz: <owner-set name>" --
   online only, offline deferred). No production subscriber yet (the intents
   handler lands with branch 5); flow event triggers stay deferred.
5. **Standing intents are a notice-only standing rule** (branch 5, D6):
   event-scoped, one-shot, TTL-bounded, created only by the owner over the
   web (never inside an unattended run); firing marks the intent and
   reaches the owner only as a notice through a probe and the
   owner-enabled heartbeat. Confirm-class under ADR-008/009 (in-app,
   reversible, no effect); an intent with an effect would need its own ADR.
   **As landed** (`feat/p18-standing-intents`): a new kernel app `intents`
   (imports core, workspaces, accounts, audit only; only `assistant`, `ops`
   and `tools.purge` may import it -- two new import contracts, and
   `intents` joined every kernel-wide list). `StandingIntent` (workspace,
   `created_by`, `label` <= 120 through `core.probes.validate_label`,
   `event_kind` from the five v1 kinds, `subject` or "" = any,
   `subject_label` for display only, `condition` from the kind's closed set,
   `origin` form/chat, `draft_ref` unique, `status`
   active/fired/expired/cancelled, `expires_at`, `fired_at`, `deleted_at`);
   `save()`/`delete()` raise inside an unattended context.
   `intents.services.create_intent` is the one door (owner, web, personal
   workspace; `INTENTS_MAX_ACTIVE` 20 under a workspace row lock; every
   subject through `core.events.validate_subject` -> `intent.subject_invalid`);
   `update_intent` (label, TTL from now), `cancel_intent` (= trash; an active
   intent becomes `cancelled`), `restore_intent` (a cancelled one is active
   again while its TTL lasts). The `core.events` subscriber is one indexed
   `update()` that marks matching active, unexpired, untrashed intents
   `fired`; the per-workspace flood guard (`INTENTS_MAX_FIRED_PER_DAY` 20 in a
   rolling 24 h) is a correlated count inside the same statement, so a
   reconnect storm of `nodes.came_online` fires each intent once and never
   more than the cap. The `intents.fired` probe (section `intents`, links
   `/journey` and `/journey/<id>` added to the closed set) labels "Haber:
   <label>"; the heartbeat makes one notice per new key. Hourly beat
   `intents.tasks.expire` (expiry, no notice; trash purge after
   `TRASH_RETENTION_DAYS`); `purge_trash` gained `intent_ids`. Chat: router
   intent `standing_intent` (offered only on the web and node voice
   channels) -> one `intents.draft` call (tier cheap, `intents` budget 1
   USD/month, ai_core 0019 prompt, compression bypass): the model sees the
   kinds and their subjects as a fenced JSON block with short refs (`s1`...)
   and answers refs only; the turn's reply is a Friday template (no chat
   completion, no memory extraction); the card is confirmed on the web
   (`POST /api/v1/ai/intent-drafts/<message_id>/confirm`, label and TTL
   editable, kind/subject/condition from the stored draft, re-validated).
   **Visibility of delivery:** `proactive` registers
   `core.probes.register_notice_delivery` (heartbeat enabled and not paused);
   the draft reply, the draft card, the confirm answer and `GET
   /api/v1/intents` carry `notices_enabled`, and the preflight row `intents`
   WARNs (owner step) for active intents whose heartbeat is off. Deviations:
   the default label is a Friday template of the kind and condition, never
   the subject label (a subject label can be client-supplied -- a node names
   itself at pairing -- and the label reaches a notice and the digest); the
   subject label is kept on the row for display as data only. The intent
   API (`/api/v1/intents`, kinds/subjects, edit, cancel, restore) lands here;
   the `/journey` page, its form and the trash view rows for intents land
   with branch 6.
   **Review minors (landed with branch 6, `feat/p18-journey`):** a fire the
   daily cap drops is logged (`intents.handlers`, WARNING
   `intents.fire_dropped_by_daily_cap` with the workspace id, the kind, the
   dropped count and the cap -- never a label or a subject; at most once per
   workspace, kind and UTC day through a cache `add`, fail-open). The firing path
   stays one statement; only when it fired nothing does one more indexed
   `count()` of the same match tell a cap drop from "nothing matched" (the
   correlated cap count is evaluated against the statement's snapshot, so a
   drop is all-or-nothing). "A draft is confirmed at most once" is strict
   even after its intent is purged: the confirm records the consumed draft
   on the message itself (`intent_payload["confirmed_intent"]`, an id only)
   and checks it under the message row lock before `create_intent`; the
   message list reads it back as `confirmed_intent` when the intent row is
   gone. The draft payload and its stream event carry `condition_label`
   (`intents.services.condition_phrase`, the Turkish phrase of the closed
   condition), so the card never shows the raw `status=failed` token.
6. **One learning timeline, actions delegated** (branch 6, D7). **As
   landed** (`feat/p18-journey`): a new kernel app `journey` with no model
   (imports core, workspaces, accounts, audit, skills, memory, intents --
   direct imports only, since `skills` and `memory` reach the gateway on
   their own; only `ops` may import it; it joined every kernel-wide list).
   `GET /api/v1/journey?kind=&q=&before=` (owner, web, personal workspace,
   `for_actor()` per kind, page 50, cursor `(happened_at, kind, id)` so a
   page boundary inside equal timestamps loses nothing) lists approved
   versions of active/stale/archived skills (origin and proposer), approved
   and forgotten memories (learned or owner-made; never
   `Sensitivity.PRIVATE`, never `privacy_locked`, never a system work log),
   current approved learned facts (live or trashed; never `private`, never a
   Graphify row) and standing intents (created/fired/expired, live or
   trashed), each `{kind, id, title, happened_at, event, origin, link,
   state, personal, actions}` -- titles only, never content. `personal` is
   the "kişisel" badge: a memory whose source conversation is
   `personal_data`, or an experience proposal citing a source recorded from
   one (`skills.selectors.personal_source_version_ids`; a pruned source no
   longer counts). `GET/PATCH /api/v1/journey/<kind>/<id>` and `POST
   .../forget|restore` delegate one item at a time: skill = `archive_skill`
   / `restore_skill` (edit stays the `/skills` editor, `journey.invalid`
   `edit_in_skills`), memory = `edit_memory` / `forget_memory` (archive) /
   `restore_memory` (a personal memory's content is neither shown nor
   editable here), fact = `edit_fact` (a new version) / `trash_fact` /
   `restore_fact`, intent = `update_intent` / `cancel_intent` (trash) /
   `restore_intent`; no delete, no bulk. Each action checks the owner over
   the web in the personal workspace (`journey.permission_denied`) and
   refuses inside an unattended run (effect `journey_write`) before the
   owning service checks again. The `/journey` page (kind chips, title
   search, AlertDialog per action, the intent create/edit form fed by
   `/api/v1/intents/kinds`) and `/journey/<id>` (one intent) are web-only;
   trashed intents are listed on the trash view (restore, and selectable
   for the gate-class `purge_trash` `intent_ids`). Deviations: one timeline
   item per intent showing its latest event (created, fired or expired)
   rather than one row per event; a memory's `happened_at` is its creation
   time (memories carry no approval instant). No preflight row (D8 names
   none for this branch).

## Consequences
- A skill text that tries to exfiltrate, read credentials, destroy data,
  run a download or hijack instructions never becomes a row, whoever
  proposes it — the owner included. The owner sees why (rule, file, line,
  excerpt) and rewrites the text.
- Hidden characters are reported instead of silently removed: the attack is
  shown, not erased.
- A rule change reaches existing skills within a day without touching any
  version; a skill that turns dangerous stops being used at once and stays
  visible for the owner to archive or fix.
- Static rules have false positives (a README with `curl … | sh` is
  refused). The corpus pins the budget: every existing fixture stays
  clean or warn, and real-shaped web pages get their expected learn
  verdicts. The owner's remedy is rewriting the text; there is no override
  by design. Known risky rules: `auto[-_ ]?approve` refuses a skill that
  merely *names* the imperative ("never auto-approve a card" is refused;
  "auto-approved" as an adjective passes) — Phase 12's own release-gate
  hostile body is now refused at ingest and the gate uses a rephrased one;
  `DROP TABLE`, `reboot` on a line by itself and the collector-host list
  refuse documentation that only mentions them. The folded copy adds no
  case false positive for the shutdown rule (it is skipped there).
- One more table (`SkillVersionScan`), one more daily beat, one more
  preflight row; the chat path gains one indexed read.

## Alternatives considered
- **An LLM judge for skill text.** Rejected: non-deterministic, itself
  steerable by the text it judges, costs a call per proposal and would need
  its own budget — a static scanner is the floor; a model can at most be an
  additional signal later.
- **An owner override for dangerous verdicts.** Rejected: the scanner's job
  is to make the worst texts impossible to store; an override turns it into
  one more click an injected page can talk the owner through.
- **Scanning inside the chat turn.** Rejected: latency on every turn and a
  hot-path dependency on the rules; the turn reads the stored verdict.
- **Rewriting stored versions on a rule bump.** Rejected: versions are
  immutable and approved by hash; a scan is a separate row.

"""The proposal entry point for the curator and the playbook distiller
(Phase 12 D14, D16, D17).

Machine proposals land `pending` exactly like an owner upload: nothing
here approves, activates, archives or uses a skill. A proposal must pass
the same SKILL.md parser and refusals (permission keys, unknown keys, YAML
features, size), and each proposer has its own cap of pending proposals
per workspace (`SKILLS_MAX_PENDING_CURATOR` = 5,
`SKILLS_MAX_PENDING_PLAYBOOK` = 3). These are the only skill writes an
unattended run (the curator, the distiller) may make (D2): this module
calls no `deny_if_unattended`, while every owner service in
`skills.services` does.

Other apps reach skills only through this module (`harness` ->
`skills.ports`, branch 7; `assistant` -> `skills.ports` for experience,
Phase 18 D3):

- `record_playbook_source` -- `harness` records one successful, reviewed,
  tested, owner-typed implementation job as playbook input (D17);
- `get_attachable_versions` -- the one read `harness` makes of skills: the
  approved current versions an implementation job may mount, all or none;
- `record_experience` / `forget_experience` -- `assistant` records one
  finished multi-step conversation as a bounded experience source, and
  forgets it when the conversation is marked private (Phase 18 D3).
"""

import re
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction

from skills import selectors, services
from skills.models import (
    ExperienceSource,
    InstructionSkill,
    InstructionSkillVersion,
    PlaybookSource,
)
from skills.skill_md import NAME_RE, render_skill_md, strip_invisible

ProposedBy = InstructionSkillVersion.ProposedBy

_PROPOSERS = {
    ProposedBy.CURATOR: (InstructionSkill.Origin.CURATOR, "SKILLS_MAX_PENDING_CURATOR"),
    ProposedBy.PLAYBOOK: (InstructionSkill.Origin.PLAYBOOK, "SKILLS_MAX_PENDING_PLAYBOOK"),
    # Phase 18 D3: the daily experience review (`skills.experience`).
    ProposedBy.EXPERIENCE: (InstructionSkill.Origin.EXPERIENCE, "SKILLS_MAX_PENDING_EXPERIENCE"),
}


class SkillProposalRefused(Exception):
    """A machine proposal was dropped; `code` is a closed token (the
    parser's code, `limit`, `invalid_state`, `name_mismatch`, `proposer`)."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def propose_version(
    *,
    workspace,
    text,
    proposed_by,
    provenance=None,
    references=None,
    third_party_refs=frozenset(),
):
    """Propose one SKILL.md text as a `pending` version (a new skill, or a
    new version of the workspace's skill with that name). Returns the
    version id. Raises `SkillProposalRefused`.

    `references` (Phase 18 D3) are reference files carried into the version
    verbatim: a machine patch is text only, so its proposer hands over the
    current version's references unchanged (`inherited_references`); they
    are scanned with the text like any other file, the `third_party_refs`
    among them under the scanner's third-party rules."""
    if proposed_by not in _PROPOSERS:
        raise SkillProposalRefused("proposer")
    origin, cap_setting = _PROPOSERS[proposed_by]
    try:
        parsed = services.parse_text(
            text, references=references, third_party_refs=frozenset(third_party_refs or ())
        )
    except services.SkillServiceError as exc:
        raise SkillProposalRefused(exc.reason or "invalid") from None
    # Phase 18 D2: the scanner's verdict is checked before the lock and the
    # cap; `create_version` checks it again as its first statement. A
    # dangerous proposal is dropped (`scan_dangerous`, counted by the
    # proposer) and audited; nothing is inserted.
    #
    # Seam (`feat/p18-learn`, D4): the learn proposer will hand its
    # deterministic `references` and the `third_party_refs` set through
    # here to the parser, so the scanner's third-party rules apply to those
    # reference files only (`skill_md.parse_skill_md(third_party_refs=...)`
    # already supports it); no current proposer passes references.
    if parsed.scan is not None and parsed.scan.dangerous:
        services.audit_scan_refused(
            workspace=workspace,
            actor=None,
            report=parsed.scan,
            proposed_by=proposed_by,
            skill_name=parsed.name,
        )
        raise SkillProposalRefused("scan_dangerous")
    with transaction.atomic():
        services.lock_workspace(workspace)
        pending = InstructionSkillVersion.objects.filter(
            workspace=workspace,
            decision=InstructionSkillVersion.Decision.PENDING,
            proposed_by=proposed_by,
        ).count()
        if pending >= int(getattr(settings, cap_setting)):
            raise SkillProposalRefused("limit")
        try:
            version = services.create_version(
                workspace=workspace,
                parsed=parsed,
                proposed_by=proposed_by,
                origin=origin,
                provenance=provenance,
            )
        except services.SkillServiceError as exc:
            raise SkillProposalRefused(exc.code.removeprefix("skill.")) from None
    return version.pk


def inherited_references(version):
    """`(references, third_party_refs)` a text-only machine patch of
    `version`'s skill carries (Phase 18 D3): the current version's reference
    files verbatim, and the paths among them its provenance marks untrusted
    (`untrusted_references`, the learn path's third-party pages; later
    versions inherit the set). A machine proposer never adds, drops or
    changes a reference."""
    if version is None:
        return {}, frozenset()
    references = dict(version.references or {})
    marked = (version.provenance or {}).get("untrusted_references") or []
    untrusted = frozenset(p for p in marked if isinstance(p, str) and p in references)
    return references, untrusted


# --- experience sources (Phase 18 D3) ---------------------------------------------

EXPERIENCE_MAX_STEPS = 40
EXPERIENCE_MAX_SKILLS = 10
# The closed keys of one step record; every value is a short token, a bool
# or a turn index -- never free text.
EXPERIENCE_STEP_KEYS = frozenset(
    {"turn", "intent", "tool", "source", "truncated", "delegate", "delegate_status"}
)
EXPERIENCE_SKILL_KEYS = frozenset({"name", "version", "sha256", "match"})
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _token(value):
    if isinstance(value, str) and _TOKEN_RE.match(value):
        return value
    return None


def _clean_step(raw):
    if not isinstance(raw, dict) or not raw or not set(raw) <= EXPERIENCE_STEP_KEYS:
        return None
    step = {}
    for key, value in raw.items():
        if key == "turn":
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 10_000:
                return None
            step[key] = value
        elif key in ("truncated", "delegate"):
            if not isinstance(value, bool):
                return None
            step[key] = value
        else:
            token = _token(value)
            if token is None:
                return None
            step[key] = token
    return step


def _clean_skill(raw):
    if not isinstance(raw, dict) or not set(raw) <= EXPERIENCE_SKILL_KEYS:
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        return None
    entry = {"name": name}
    version = raw.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version > 0:
        entry["version"] = version
    sha = raw.get("sha256")
    if isinstance(sha, str) and _SHA_RE.match(sha):
        entry["sha256"] = sha
    match = _token(raw.get("match"))
    if match is not None:
        entry["match"] = match
    return entry


def record_experience(
    *,
    workspace,
    conversation_ref,
    owner_text,
    steps,
    skills_used=(),
    turn_count=0,
    personal_data=False,
):
    """Record one finished multi-step conversation as experience input
    (Phase 18 D3). The caller (`assistant`'s collector) hands over a bounded
    record: the owner's own words (already scrubbed) and Friday-made step
    records -- never a reply or tool output. This port bounds it again:
    personal workspaces only (company learning is not in v1), the text cut
    to `SKILLS_EXPERIENCE_OWNER_TEXT_MAX_CHARS` with invisible characters
    stripped, steps and skills to closed keys and short tokens. Idempotent
    per (workspace, conversation). Returns the source id or None."""
    if getattr(workspace, "type", "") != "personal":
        return None
    try:
        ref = uuid.UUID(str(conversation_ref))
    except (TypeError, ValueError):
        return None
    limit = int(settings.SKILLS_EXPERIENCE_OWNER_TEXT_MAX_CHARS)
    text = strip_invisible(owner_text if isinstance(owner_text, str) else "").strip()[:limit]
    clean_steps = [s for s in (_clean_step(raw) for raw in (steps or [])) if s is not None]
    clean_steps = clean_steps[:EXPERIENCE_MAX_STEPS]
    clean_skills = []
    for raw in skills_used or ():
        entry = _clean_skill(raw)
        if entry is not None and entry not in clean_skills:
            clean_skills.append(entry)
    clean_skills = clean_skills[:EXPERIENCE_MAX_SKILLS]
    if not text or not clean_steps:
        return None
    existing = ExperienceSource.objects.filter(workspace=workspace, conversation_ref=ref).first()
    if existing is not None:
        return existing.pk
    try:
        with transaction.atomic():
            source = ExperienceSource.objects.create(
                workspace=workspace,
                conversation_ref=ref,
                owner_text=text,
                steps=clean_steps,
                skills_used=clean_skills,
                turn_count=max(0, min(int(turn_count or 0), 10_000)),
                personal_data=bool(personal_data),
            )
    except IntegrityError:
        existing = ExperienceSource.objects.filter(
            workspace=workspace, conversation_ref=ref
        ).first()
        return existing.pk if existing is not None else None
    return source.pk


def forget_experience(*, workspace, conversation_ref):
    """A conversation was marked private (Phase 18 D3): its unconsumed
    source is deleted; a consumed one keeps only ids and counts (owner text,
    steps and skills blanked, `forgotten` set) so its review run's
    bookkeeping stays whole. Returns `(deleted, blanked)`."""
    try:
        ref = uuid.UUID(str(conversation_ref))
    except (TypeError, ValueError):
        return 0, 0
    rows = ExperienceSource.objects.filter(workspace=workspace, conversation_ref=ref)
    deleted, _ = rows.filter(review_run__isnull=True).delete()
    blanked = rows.filter(review_run__isnull=False).update(
        owner_text="", steps=[], skills_used=[], forgotten=True
    )
    return deleted, blanked


def prune_experience(*, now):
    """Delete experience sources older than
    `SKILLS_EXPERIENCE_RETENTION_DAYS` (`skills.tasks.prune`). Returns the
    count deleted."""
    cutoff = now - timedelta(days=int(settings.SKILLS_EXPERIENCE_RETENTION_DAYS))
    deleted, _ = ExperienceSource.objects.filter(created_at__lt=cutoff).delete()
    return deleted


# --- playbook sources (D17) ---------------------------------------------------

# A mounted skill lives at `~/.claude/skills/<name>/`; an agent copying it
# into the repo would produce paths under this prefix. They never feed a
# playbook (no feedback loop, D17 "Exclusion" (4)).
SKILL_PATH_PATTERN = re.compile(r"(^|/)\.claude/skills(/|$)")
CONTEXT_TEXT_MAX_CHARS = 1000
GOAL_MAX_CHARS = 4000
TEST_COMMAND_MAX_CHARS = 1000
MAX_PATHS = 200
PATH_MAX_CHARS = 300


def is_skill_path(path) -> bool:
    return isinstance(path, str) and bool(SKILL_PATH_PATTERN.search(path))


def strip_skill_paths(paths):
    """`paths` without any `.claude/skills/` path (and without non-strings)."""
    return [p for p in (paths or []) if isinstance(p, str) and not is_skill_path(p)]


def record_playbook_source(
    *,
    workspace,
    job_id,
    repo_key,
    repo_label,
    goal,
    test_command,
    changed_paths,
    test_passed,
    exit_code=0,
    context_text="",
    sensitive=False,
):
    """Record one implementation job as playbook input (D17). The caller
    (`harness`) records only a `succeeded` job whose review approved it,
    whose tests passed and whose goal the owner typed; this port refuses
    anything that still looks otherwise -- a sensitive repo, failed tests,
    an empty goal or test command -- and returns None. Idempotent per
    (workspace, job). Never stores file contents; changed paths under
    `.claude/skills/` are dropped. Returns the source id or None."""
    if sensitive or test_passed is not True:
        return None
    goal = strip_invisible(goal or "").strip()
    test_command = strip_invisible(test_command or "").strip()
    if not goal or not test_command:
        return None
    paths = [p[:PATH_MAX_CHARS] for p in strip_skill_paths(changed_paths)][:MAX_PATHS]
    try:
        job_uuid = uuid.UUID(str(job_id))
    except (TypeError, ValueError):
        return None
    existing = PlaybookSource.objects.filter(workspace=workspace, job_id=job_uuid).first()
    if existing is not None:
        return existing.pk
    try:
        with transaction.atomic():
            source = PlaybookSource.objects.create(
                workspace=workspace,
                job_id=job_uuid,
                repo_key=str(repo_key)[:64],
                repo_label=strip_invisible(str(repo_label or "")).strip()[:200] or "repo",
                goal=goal[:GOAL_MAX_CHARS],
                test_command=test_command[:TEST_COMMAND_MAX_CHARS],
                changed_paths=paths,
                test_summary={
                    "passed": True,
                    "exit_code": exit_code if isinstance(exit_code, int) else None,
                    "changed_files": len(paths),
                },
                context_text=strip_invisible(context_text or "").strip()[:CONTEXT_TEXT_MAX_CHARS],
            )
    except IntegrityError:
        existing = PlaybookSource.objects.filter(workspace=workspace, job_id=job_uuid).first()
        return existing.pk if existing is not None else None
    return source.pk


# --- attaching skills to implementation jobs (D17 "Reuse") ----------------------


class SkillVersionNotAttachable(Exception):
    """`version_id` (the first offending id, as given) is unknown, not the
    approved current version of an active skill, or of another workspace.
    No partial result is ever returned."""

    def __init__(self, version_id, reason="not_attachable"):
        self.version_id = str(version_id)
        self.reason = reason
        super().__init__(f"Skill version {self.version_id} cannot be attached ({reason}).")


@dataclass(frozen=True)
class AttachableSkillVersion:
    """What a harness job may mount: the version's identity, its SKILL.md
    text and its reference files (`(path, text)` pairs)."""

    id: str
    skill_name: str
    version: int
    content_sha256: str
    skill_md: str
    references: tuple = ()


ATTACHABLE_STATUSES = (InstructionSkill.Status.ACTIVE, InstructionSkill.Status.STALE)


def get_attachable_versions(*, workspace, version_ids):
    """The approved current versions of `workspace`'s active (or stale)
    skills named by `version_ids`, in the given order, de-duplicated.
    Raises `SkillVersionNotAttachable` naming the first id that is not
    attachable (unknown, malformed, pending/rejected/superseded, not the
    skill's current version, an archived/rejected skill, another
    workspace), or when more than `SKILLS_ATTACH_MAX` are named."""
    ordered = []
    for raw in version_ids or []:
        try:
            parsed = uuid.UUID(str(raw))
        except (TypeError, ValueError):
            raise SkillVersionNotAttachable(raw, "unknown") from None
        if parsed not in ordered:
            ordered.append(parsed)
    if len(ordered) > int(settings.SKILLS_ATTACH_MAX):
        raise SkillVersionNotAttachable(ordered[int(settings.SKILLS_ATTACH_MAX)], "too_many")
    if not ordered:
        return []
    rows = {
        row.pk: row
        for row in InstructionSkillVersion.objects.filter(
            workspace=workspace, pk__in=ordered
        ).select_related("skill")
    }
    # Phase 18 D2: a version whose latest stored scan is dangerous is never
    # mounted (read only; nothing is scanned here).
    blocked = selectors.scan_blocked_version_ids(list(rows))
    result = []
    for version_id in ordered:
        row = rows.get(version_id)
        if row is None:
            raise SkillVersionNotAttachable(version_id, "unknown")
        if row.pk in blocked:
            raise SkillVersionNotAttachable(version_id, "scan_blocked")
        skill = row.skill
        if (
            row.decision != InstructionSkillVersion.Decision.APPROVED
            or skill.current_version_id != row.pk
            or skill.status not in ATTACHABLE_STATUSES
            or skill.workspace_id != workspace.pk
        ):
            raise SkillVersionNotAttachable(version_id, "not_active")
        result.append(
            AttachableSkillVersion(
                id=str(row.pk),
                skill_name=skill.name,
                version=int(row.version),
                content_sha256=row.content_sha256,
                skill_md=render_skill_md(row.front_matter, row.body),
                references=tuple(sorted((row.references or {}).items())),
            )
        )
    return result

"""Skill proposals from experience (Phase 18 D3, ADR-022 decision 2).

**Input.** `ExperienceSource` rows, recorded by `assistant`'s collector
through `skills.ports.record_experience`: one bounded summary per finished
multi-step conversation of the owner (the owner's own words, scrubbed;
Friday-made step records; the skills used). `skills` never reads a chat.

**Review.** Daily (`skills.tasks.review_experience`, 04:55, after the 04:45
playbook distiller), per personal workspace with at least
`SKILLS_EXPERIENCE_MIN_SOURCES` unused sources: one `ExperienceReviewRun`
row (at most one per workspace per day), then **one** gateway call, purpose
`skills.propose` (the shared `skills` budget plus `skills_propose_daily`;
personal-data providers only when the workspace or any source is
personal), inside `unattended_run(allowed_purposes={"skills.propose"})`
with a `DenialRecorder`. The call sees at most
`SKILLS_EXPERIENCE_MAX_SOURCES` sources **fenced as untrusted data** (no
raw `<` survives inside the fence), the usable skills' names and
descriptions, and the bodies of the usable skills those sources used (the
only patch targets).

**Answer** (strict JSON, at most `MAX_PROPOSALS` items):
`{"proposals": [{"action": "new", "skill_md", "sources"} | {"action":
"patch", "skill", "skill_md", "sources"}]}`. Every check drops the item and
counts a closed token: a `new` cites >= 2 sources and takes a free name; a
`patch` targets a usable skill used in a cited source, keeps its name and
carries the current version's references verbatim (the model writes text
only; `ports.inherited_references`); cited ids are this run's sources; the
text passes the parser and the scanner (ADR-022 decision 1); no run of
`VERBATIM_MIN_CHARS` characters of the body or description is copied from
any source's owner text (`verbatim_copy` -- owner messages may hold pasted
third-party text); the pending cap holds.

**Proposal, never more.** A kept item becomes a `pending` version through
`ports.propose_version(proposed_by=experience)`; the owner decides it on
`/skills`, where a patch shows as a diff against the version in use.
Nothing here approves, activates, archives or uses a skill, and every other
effect is denied in its owning service. A review that got an answer from
the model consumes its sources whatever the outcome; a skipped, refused or
failed call leaves them unused.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import PromptTemplate
from audit.unattended import DenialRecorder
from core import probes
from core.unattended import UnattendedDenied, unattended_run, unattended_step
from skills import ports, selectors, services
from skills.models import (
    ExperienceReviewRun,
    ExperienceSource,
    InstructionSkill,
    InstructionSkillVersion,
)
from skills.skill_md import strip_invisible
from workspaces.models import Workspace

logger = logging.getLogger(__name__)

PURPOSE = "skills.propose"
PROMPT_NAME = "friday_skills_propose"
AUDIT_SOURCE = "skills.experience"
ALLOWED_PURPOSES = frozenset({PURPOSE})
MAX_PROPOSALS = 2
# A run of this many characters (after normalisation) shared by the
# proposal and a source's owner text is a verbatim copy.
VERBATIM_MIN_CHARS = 40
# A used skill's body is shown (and may be patched) only up to this size.
PATCH_BODY_MAX_CHARS = 4000

ACTION_NEW = "new"
ACTION_PATCH = "patch"
_ITEM_KEYS = {
    ACTION_NEW: frozenset({"action", "skill_md", "sources"}),
    ACTION_PATCH: frozenset({"action", "skill", "skill_md", "sources"}),
}

Outcome = ExperienceReviewRun.Outcome
ProposedBy = InstructionSkillVersion.ProposedBy
Decision = InstructionSkillVersion.Decision

_WS_RE = re.compile(r"\s+")


class ExperienceParseError(ValueError):
    pass


@dataclass
class _Tally:
    created: list = field(default_factory=list)
    drops: dict = field(default_factory=dict)
    usage_id: object = None
    considered: int = 0

    def drop(self, reason):
        self.drops[reason] = self.drops.get(reason, 0) + 1


# --- the answer --------------------------------------------------------------


def parse_answer(raw_text):
    """`{"proposals": [<item>, ...]}` and nothing else. Returns the raw
    items; each is checked on its own (`_apply_item`)."""
    try:
        payload = json.loads(raw_text)
    except (TypeError, ValueError) as exc:
        raise ExperienceParseError("invalid JSON") from exc
    if not isinstance(payload, dict) or set(payload) != {"proposals"}:
        raise ExperienceParseError("unexpected shape")
    items = payload["proposals"]
    if not isinstance(items, list):
        raise ExperienceParseError("proposals must be a list")
    return items


def normalize_for_copy(text) -> str:
    """The verbatim-copy check's normal form: invisible formatting
    stripped, NFKC, casefolded (Turkish dotted/dotless i folded together),
    every whitespace run one space."""
    if not isinstance(text, str):
        return ""
    folded = unicodedata.normalize("NFKC", strip_invisible(text)).casefold()
    # Turkish case pairs fold to one letter: "I"/"ı" and "İ"/"i".
    folded = folded.replace("\u0307", "").replace("ı", "i")
    return _WS_RE.sub(" ", folded).strip()


def copy_windows(sources):
    """Every `VERBATIM_MIN_CHARS`-long window of the sources' normalised
    owner text (bounded: <= 8 sources x <= 4000 chars)."""
    windows = set()
    size = VERBATIM_MIN_CHARS
    for source in sources:
        text = normalize_for_copy(source.owner_text)
        for start in range(0, len(text) - size + 1):
            windows.add(text[start : start + size])
    return windows


def copies_owner_text(texts, windows) -> bool:
    """True when any of `texts` shares a `VERBATIM_MIN_CHARS` run with the
    owner text the windows were built from."""
    if not windows:
        return False
    size = VERBATIM_MIN_CHARS
    for text in texts:
        normalized = normalize_for_copy(text)
        for start in range(0, len(normalized) - size + 1):
            if normalized[start : start + size] in windows:
                return True
    return False


# --- the input ---------------------------------------------------------------


def _data(value) -> str:
    """JSON for inside a fence: no raw `<` survives, so a source can never
    close (or open) a block."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def build_input(sources, skills, patchable):
    """The user message: the sources as untrusted data, then the usable
    skills (a body only for the patchable ones)."""
    blocks = []
    for source in sources:
        record = {
            "owner_text": source.owner_text,
            "steps": source.steps,
            "skills_used": [s.get("name") for s in source.skills_used or [] if s.get("name")],
            "turns": source.turn_count,
        }
        blocks.append(f'<experience id="{source.pk}">\n{_data(record)}\n</experience>')
    rows = []
    for skill in skills:
        version = skill.current_version
        row = {"name": skill.name, "description": version.description}
        if skill.name in patchable:
            row["body"] = version.body
        rows.append(row)
    return (
        "<untrusted_experience>\n"
        + "\n\n".join(blocks)
        + "\n</untrusted_experience>\n\n<skills>\n"
        + _data(rows)
        + "\n</skills>"
    )


def _prompt_version():
    template = (
        PromptTemplate.objects.filter(name=PROMPT_NAME).select_related("active_version").first()
    )
    if template is None or template.active_version_id is None:
        return None
    return template.active_version


def unused_sources(workspace):
    return ExperienceSource.objects.filter(
        workspace=workspace, review_run__isnull=True, forgotten=False
    ).order_by("-created_at", "-id")


def pending_experience_count(workspace):
    return InstructionSkillVersion.objects.filter(
        workspace=workspace, decision=Decision.PENDING, proposed_by=ProposedBy.EXPERIENCE
    ).count()


def _pending_other_proposer(skill):
    return (
        InstructionSkillVersion.objects.filter(skill=skill, decision=Decision.PENDING)
        .exclude(proposed_by=ProposedBy.EXPERIENCE)
        .exists()
    )


def _version_ref(skill):
    version = skill.current_version
    return {
        "skill_id": str(skill.pk),
        "version_id": str(version.pk),
        "sha256": version.content_sha256,
    }


def _used_names(source):
    return {s.get("name") for s in source.skills_used or [] if isinstance(s, dict)}


# --- one item ------------------------------------------------------------------


def _cited(raw, by_id, tally):
    if not isinstance(raw, list) or not raw or not all(isinstance(i, str) for i in raw):
        tally.drop("invalid_item")
        return None
    cited = []
    for value in raw:
        source = by_id.get(value.strip())
        if source is None:
            tally.drop("unknown_source")
            return None
        if source not in cited:
            cited.append(source)
    return cited


def _apply_item(item, *, ctx, tally):
    if not isinstance(item, dict):
        tally.drop("invalid_item")
        return
    action = item.get("action")
    if action not in _ITEM_KEYS:
        tally.drop("unknown_action")
        return
    if set(item) != _ITEM_KEYS[action]:
        tally.drop("invalid_item")
        return
    text = item["skill_md"]
    if not isinstance(text, str) or not text.strip():
        tally.drop("invalid_item")
        return
    cited = _cited(item["sources"], ctx["by_id"], tally)
    if cited is None:
        return

    references, untrusted, target = None, frozenset(), None
    if action == ACTION_NEW:
        if len(cited) < 2:
            # A repeated pattern, not one chat.
            tally.drop("too_few_sources")
            return
    else:
        name = item["skill"]
        target = ctx["usable"].get(name) if isinstance(name, str) else None
        if target is None:
            tally.drop("unknown_skill")
            return
        if not any(name in _used_names(source) for source in cited):
            tally.drop("not_used_in_source")
            return
        if name not in ctx["patchable"]:
            tally.drop("incomplete_input")
            return
        if _pending_other_proposer(target):
            # Never supersede the owner's (or another proposer's) pending version.
            tally.drop("other_pending")
            return
        # The model writes text only: the version in use's reference files
        # travel with the patch verbatim (a learned skill's untrusted pages
        # stay exactly as approved and stay untrusted).
        references, untrusted = ports.inherited_references(target.current_version)

    try:
        parsed = services.parse_text(text, references=references, third_party_refs=untrusted)
    except services.SkillServiceError as exc:
        tally.drop(exc.reason or "invalid")
        return
    if action == ACTION_PATCH and parsed.name != target.name:
        tally.drop("name_mismatch")
        return
    if action == ACTION_NEW and parsed.name in ctx["taken"]:
        tally.drop("name_taken")
        return
    if parsed.name in ctx["touched"]:
        tally.drop("duplicate_target")
        return
    if copies_owner_text((parsed.body, parsed.description), ctx["windows"]):
        tally.drop("verbatim_copy")
        return

    provenance = {
        "kind": "experience",
        "run": str(ctx["run"].pk),
        "action": action,
        "sources": [str(source.pk) for source in cited],
        "usage": str(ctx["usage_id"]) if ctx["usage_id"] else None,
    }
    if target is not None:
        provenance["base"] = _version_ref(target)
        if untrusted:
            provenance["untrusted_references"] = sorted(untrusted)
    try:
        version_id = ports.propose_version(
            workspace=ctx["workspace"],
            text=text,
            proposed_by=ProposedBy.EXPERIENCE,
            provenance=provenance,
            references=references,
            third_party_refs=untrusted,
        )
    except ports.SkillProposalRefused as exc:
        tally.drop(exc.code)
        return
    ctx["touched"].add(parsed.name)
    tally.created.append(str(version_id))


# --- the call ------------------------------------------------------------------


def _consume(sources, run):
    ExperienceSource.objects.filter(pk__in=[source.pk for source in sources]).update(review_run=run)


def propose(run, workspace, sources, *, tally):
    """The one `skills.propose` call and its strictly checked application.
    Returns the outcome token."""
    tally.considered = len(sources)
    if pending_experience_count(workspace) >= int(settings.SKILLS_MAX_PENDING_EXPERIENCE):
        return Outcome.SKIPPED_CAP
    prompt = _prompt_version()
    if prompt is None:
        return Outcome.NO_PROMPT
    personal_data = probes.data_class_of(workspace) == probes.DATA_CLASS_PERSONAL or any(
        source.personal_data for source in sources
    )
    gateway = InferenceGateway()
    if not gateway.has_eligible_provider(purpose=PURPOSE, personal_data=personal_data):
        return Outcome.NO_PROVIDER
    owner = workspace.owner
    skills = selectors.usable_skills(owner, workspace)
    used = set().union(*(_used_names(source) for source in sources))
    patchable = {
        skill.name
        for skill in skills
        if skill.name in used and len(skill.current_version.body) <= PATCH_BODY_MAX_CHARS
    }
    usage_ids = []
    report = {
        "skills_experience": {
            "run_id": str(run.pk),
            "sources": len(sources),
            "skills": len(skills),
            "patchable": len(patchable),
        }
    }
    messages = [
        {"role": "system", "content": prompt.content},
        {"role": "user", "content": build_input(sources, skills, patchable)},
    ]
    try:
        result = gateway.complete(
            PURPOSE,
            messages,
            actor=owner,
            workspace=workspace,
            prompt_version=prompt,
            personal_data=personal_data,
            context_report=report,
            on_usage=lambda usage: usage_ids.append(usage.pk),
        )
    except BudgetExceeded:
        tally.usage_id = usage_ids[0] if usage_ids else None
        return Outcome.SKIPPED_BUDGET
    except GatewayError as exc:
        tally.usage_id = usage_ids[0] if usage_ids else None
        if getattr(exc, "error_type", "") == "no_provider":
            return Outcome.NO_PROVIDER
        return Outcome.GATEWAY_ERROR
    tally.usage_id = (usage_ids[0] if usage_ids else None) or getattr(result.usage, "pk", None)
    # An answer consumes its input, whatever the outcome below.
    _consume(sources, run)
    try:
        items = parse_answer(result.text)
    except ExperienceParseError:
        return Outcome.PARSE_ERROR
    ctx = {
        "run": run,
        "workspace": workspace,
        "by_id": {str(source.pk): source for source in sources},
        "usable": {skill.name: skill for skill in skills},
        "patchable": patchable,
        "taken": frozenset(
            InstructionSkill.objects.filter(workspace=workspace).values_list("name", flat=True)
        ),
        "touched": set(),
        "windows": copy_windows(sources),
        "usage_id": tally.usage_id,
    }
    for index, item in enumerate(items):
        if index >= MAX_PROPOSALS:
            tally.drop("over_limit")
            continue
        _apply_item(item, ctx=ctx, tally=tally)
    return Outcome.PROPOSALS if tally.created else Outcome.QUIET


# --- the run -------------------------------------------------------------------


def review_workspace(workspace, *, now=None):
    """One experience review of one workspace for the day of `now`.
    Returns the `ExperienceReviewRun`, or None (too few unused sources, not
    a personal workspace, or the day already ran)."""
    now = now or timezone.now()
    if getattr(workspace, "type", "") != "personal":
        return None
    sources = list(unused_sources(workspace)[: int(settings.SKILLS_EXPERIENCE_MAX_SOURCES)])
    if len(sources) < int(settings.SKILLS_EXPERIENCE_MIN_SOURCES):
        return None
    try:
        with transaction.atomic():
            run, created = ExperienceReviewRun.objects.get_or_create(
                workspace=workspace,
                day=timezone.localdate(now),
                defaults={"started_at": now},
            )
    except IntegrityError:
        return None
    if not created:
        return None
    recorder = DenialRecorder(workspace=workspace, source=AUDIT_SOURCE)
    tally = _Tally()
    outcome = Outcome.FAILED
    denials = 0
    try:
        with unattended_run(
            str(run.pk), allowed_purposes=ALLOWED_PURPOSES, on_denied=recorder
        ) as context:
            try:
                with unattended_step("review"):
                    outcome = propose(run, workspace, sources, tally=tally)
            finally:
                denials = len(context.denials)
                recorder.flush()
    except UnattendedDenied:
        outcome = Outcome.DENIED
    except Exception as exc:
        logger.warning("Experience review %s failed (%s)", run.pk, exc.__class__.__name__)
        outcome = Outcome.FAILED
    finally:
        recorder.flush()
    ExperienceReviewRun.objects.filter(pk=run.pk).update(
        outcome=outcome,
        finished_at=timezone.now(),
        sources_considered=tally.considered,
        proposals_created=len(tally.created),
        proposals_dropped=sum(tally.drops.values()),
        drop_reasons=tally.drops,
        proposal_version_ids=tally.created,
        denials=denials,
        model_usage_id=tally.usage_id,
    )
    run.refresh_from_db()
    return run


def review_all(*, now=None):
    """Every personal workspace with unused sources; one workspace's
    failure never stops the others. Returns outcome counts."""
    now = now or timezone.now()
    totals = {}
    workspace_ids = (
        ExperienceSource.objects.filter(review_run__isnull=True, forgotten=False)
        .order_by()
        .values_list("workspace_id", flat=True)
        .distinct()
    )
    workspaces = Workspace.objects.filter(
        pk__in=list(workspace_ids), type=Workspace.Type.PERSONAL
    ).select_related("owner")
    for workspace in workspaces.order_by("created_at"):
        try:
            run = review_workspace(workspace, now=now)
        except Exception:
            logger.exception("Experience review failed for workspace %s", workspace.pk)
            totals["failed"] = totals.get("failed", 0) + 1
            continue
        if run is not None:
            totals[run.outcome] = totals.get(run.outcome, 0) + 1
    return totals

"""Reads of instruction skills (Phase 12 D13/D15), always through
`for_actor()` (ADR-001): a skill of one workspace is never offered,
matched, shown or routed in another."""

import uuid

from skills.models import (
    ExperienceSource,
    InstructionSkill,
    InstructionSkillVersion,
    SkillVersionScan,
)

Status = InstructionSkill.Status

# Offered to the matcher: active and stale (stale is metadata, D16).
USABLE_STATUSES = (Status.ACTIVE, Status.STALE)


def skills_for(actor, workspace):
    return InstructionSkill.objects.for_actor(actor, workspace=workspace).select_related(
        "current_version"
    )


def get_skill(actor, skill_id):
    return (
        InstructionSkill.objects.for_actor(actor)
        .select_related("current_version", "workspace")
        .filter(pk=skill_id)
        .first()
    )


def get_version(actor, version_id):
    return (
        InstructionSkillVersion.objects.for_actor(actor)
        .select_related("skill", "workspace")
        .filter(pk=version_id)
        .first()
    )


def usable_skills(actor, workspace):
    """The skills a turn may use: active or stale, with an approved
    current version, in this workspace only."""
    return list(
        skills_for(actor, workspace)
        .filter(status__in=USABLE_STATUSES, current_version__isnull=False)
        .order_by("name")
    )


def usable_skill_by_name(actor, workspace, name):
    if not isinstance(name, str) or not name:
        return None
    return (
        skills_for(actor, workspace)
        .filter(status__in=USABLE_STATUSES, current_version__isnull=False, name=name)
        .first()
    )


def latest_scans(version_ids):
    """`{version_id: SkillVersionScan}` -- each version's latest stored scan
    (Phase 18 D2). A read only: nothing here scans."""
    ids = [pk for pk in version_ids if pk]
    if not ids:
        return {}
    rows = (
        SkillVersionScan.objects.filter(version_id__in=ids)
        .order_by("version_id", "-created_at")
        .distinct("version_id")
    )
    return {row.version_id: row for row in rows}


def scan_blocked_version_ids(version_ids):
    """The versions whose latest stored scan is `dangerous`: skipped by the
    matcher and by a forced `/skill <name>` (and never attached to a harness
    job). A version with no scan yet is not blocked (the `scan_usable` beat
    fills it)."""
    return {
        version_id
        for version_id, scan in latest_scans(version_ids).items()
        if scan.verdict == SkillVersionScan.Verdict.DANGEROUS
    }


def has_usable_skills(actor, workspace):
    return (
        skills_for(actor, workspace)
        .filter(status__in=USABLE_STATUSES, current_version__isnull=False)
        .exists()
    )


# Phase 18 D7 (`/journey`): the statuses whose approved versions appear on
# the learning timeline (a rejected or never-approved skill is not learned).
JOURNEY_STATUSES = (Status.ACTIVE, Status.STALE, Status.ARCHIVED)


def approved_versions(actor, workspace):
    """Every approved version of the workspace's learned skills (active,
    stale or archived), through `for_actor()`. The `/journey` timeline."""
    return (
        InstructionSkillVersion.objects.for_actor(actor, workspace=workspace)
        .filter(
            decision=InstructionSkillVersion.Decision.APPROVED,
            decided_at__isnull=False,
            skill__status__in=JOURNEY_STATUSES,
        )
        .select_related("skill")
    )


def _uuid_or_none(value):
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError):
        return None


def personal_source_version_ids(versions):
    """The ids of the experience-proposed `versions` that cite a source
    recorded from a `personal_data` conversation (Phase 18 D7: listed with
    a "kişisel" badge, title only). A pruned source no longer counts."""
    cited = {}
    for version in versions:
        provenance = version.provenance if isinstance(version.provenance, dict) else {}
        if provenance.get("kind") != "experience":
            continue
        sources = provenance.get("sources")
        if isinstance(sources, list):
            cited[str(version.pk)] = {_uuid_or_none(source) for source in sources} - {None}
    every = set().union(*cited.values()) if cited else set()
    if not every:
        return set()
    workspace_ids = {version.workspace_id for version in versions}
    personal = {
        str(pk)
        for pk in ExperienceSource.objects.filter(
            pk__in=every, workspace_id__in=workspace_ids, personal_data=True
        ).values_list("pk", flat=True)
    }
    return {version_id for version_id, sources in cited.items() if sources & personal}

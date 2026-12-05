"""Reads of instruction skills (Phase 12 D13/D15), always through
`for_actor()` (ADR-001): a skill of one workspace is never offered,
matched, shown or routed in another."""

from skills.models import InstructionSkill, InstructionSkillVersion, SkillVersionScan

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

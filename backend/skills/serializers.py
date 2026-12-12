"""Payloads of the `/skills` surface (Phase 12 D20). Owner-only views, so
the owner sees the full text of every version (that is what they approve)."""

from rest_framework import serializers

from skills.models import InstructionSkill, InstructionSkillVersion
from skills.scanner import SCANNER_VERSION
from skills.selectors import latest_scans
from skills.services import untrusted_reference_paths
from skills.skill_md import render_skill_md

TEXT_MAX_CHARS = 200_000


class SkillTextSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=TEXT_MAX_CHARS, trim_whitespace=False)


class DecisionSerializer(serializers.Serializer):
    sha256 = serializers.RegexField(r"^[0-9a-f]{64}$")
    # Phase 18 D2: the id of the `warn` scan the owner read (required for a
    # `warn` verdict; a stale id is refused).
    acknowledged_scan = serializers.UUIDField(required=False, allow_null=True)


class RejectSerializer(serializers.Serializer):
    sha256 = serializers.RegexField(r"^[0-9a-f]{64}$", required=False)


class EditApproveSerializer(serializers.Serializer):
    sha256 = serializers.RegexField(r"^[0-9a-f]{64}$")
    text = serializers.CharField(max_length=TEXT_MAX_CHARS, trim_whitespace=False)


class DismissSuggestionSerializer(serializers.Serializer):
    run_id = serializers.UUIDField()
    skill_id = serializers.UUIDField()


def curator_run_payload(run):
    if run is None:
        return None
    return {
        "id": str(run.pk),
        "week": run.week,
        "outcome": run.outcome,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "stale_marked": run.stale_marked,
        "reactivated": run.reactivated,
        "skills_considered": run.skills_considered,
        "proposals_created": run.proposals_created,
        "proposals_dropped": run.proposals_dropped,
        "drop_reasons": run.drop_reasons,
        "proposal_version_ids": run.proposal_version_ids,
    }


def suggestion_payload(run, suggestion, skill, names):
    into = suggestion.get("into_skill_id")
    return {
        "run_id": str(run.pk),
        "skill_id": str(skill.pk),
        "skill_name": skill.name,
        "skill_status": skill.status,
        "use_count": skill.use_count,
        "last_used_at": skill.last_used_at.isoformat() if skill.last_used_at else None,
        "reason": suggestion.get("reason", ""),
        "into_skill_id": into,
        "into_skill_name": names.get(into) if into else None,
    }


def version_summary(version):
    if version is None:
        return None
    return {
        "id": str(version.pk),
        "version": version.version,
        "sha256": version.content_sha256,
        "decision": version.decision,
        "proposed_by": version.proposed_by,
        "description": version.description,
        "created_at": version.created_at.isoformat(),
        "decided_at": version.decided_at.isoformat() if version.decided_at else None,
    }


def scan_payload(scan):
    """A stored scan for the owner's card (Phase 18 D2): verdict, rules'
    findings (file, line, escaped-on-render excerpt) and whether it was made
    under the current rules."""
    if scan is None:
        return None
    return {
        "id": str(scan.pk),
        "verdict": scan.verdict,
        "scanner_version": scan.scanner_version,
        "current": scan.scanner_version == SCANNER_VERSION,
        "findings": list(scan.findings or []),
        "created_at": scan.created_at.isoformat(),
    }


def report_payload(report):
    """An unstored `ScanReport` (a refused text: nothing was inserted)."""
    if report is None:
        return None
    return {
        "verdict": report.verdict,
        "scanner_version": report.scanner_version,
        "findings": report.findings_payload(),
    }


_LOOKUP = object()


def version_payload(version, scan=_LOOKUP):
    if scan is _LOOKUP:
        scan = latest_scans([version.pk]).get(version.pk)
    return {
        **version_summary(version),
        "skill_id": str(version.skill_id),
        "front_matter": version.front_matter,
        "body": version.body,
        "references": version.references,
        "text": render_skill_md(version.front_matter, version.body),
        "provenance": version.provenance,
        "scan": scan_payload(scan),
        # Phase 18 D4: the references that are third-party text (a learned
        # skill's), shown and used as untrusted data -- decided in code.
        "untrusted_references": sorted(untrusted_reference_paths(version)),
    }


def skill_summary(skill, *, pending=0):
    return {
        "id": str(skill.pk),
        "workspace": str(skill.workspace_id),
        "name": skill.name,
        "status": skill.status,
        "origin": skill.origin,
        "use_count": skill.use_count,
        "last_used_at": skill.last_used_at.isoformat() if skill.last_used_at else None,
        "current_version": version_summary(skill.current_version),
        "pending_versions": pending,
        "created_at": skill.created_at.isoformat(),
    }


def skill_detail(skill):
    versions = list(InstructionSkillVersion.objects.filter(skill=skill).order_by("-version"))
    pending = sum(1 for v in versions if v.decision == InstructionSkillVersion.Decision.PENDING)
    scans = latest_scans([v.pk for v in versions])
    for version in versions:
        version.skill = skill
    return {
        **skill_summary(skill, pending=pending),
        "versions": [version_payload(version, scans.get(version.pk)) for version in versions],
    }


STATUSES = [choice for choice, _ in InstructionSkill.Status.choices]


def learn_job_payload(job):
    """One `/öğren` job for `/skills` (Phase 18 D4): its state and closed
    outcome, the sources' labels/URLs (the owner's own), fetch times and
    hashes -- never the text."""
    return {
        "id": str(job.pk),
        "kind": job.kind,
        "status": job.status,
        "outcome": job.outcome,
        "reason": job.reason,
        "sources": [
            {
                "label": source.get("label", ""),
                "url": source.get("url", ""),
                "sha256": source.get("sha256", ""),
                "chars": source.get("chars", 0),
                "fetched_at": source.get("fetched_at", ""),
            }
            for source in job.sources or []
            if isinstance(source, dict)
        ],
        "references": job.references_count,
        "truncated": job.truncated,
        "text_deleted": job.text_deleted_at is not None,
        "version_id": str(job.version_id) if job.version_id else None,
        "skill_id": str(job.version.skill_id) if job.version_id else None,
        "created_at": job.created_at.isoformat(),
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }

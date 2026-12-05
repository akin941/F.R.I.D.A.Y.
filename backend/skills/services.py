"""The staged approval lifecycle of instruction skills (Phase 12 D14).

Every decision -- approve, edit-then-approve, reject, archive, restore --
is the workspace owner's, over the web (`core.owner_web`), one item at a
time. There is **no bulk approve** and no "allow always": a version is
approved by its content hash, and a version whose hash differs from the
one the owner was shown is refused (`skill.version_changed`). No model
approves, ranks-to-approve or promotes anything; curator and playbook
proposals land `pending` like an upload (`skills.ports`).

**Scan (Phase 18 D2, ADR-022).** `create_version` -- the one insert behind
every proposer -- checks the `ParsedSkill`'s ingest scan as its first
statement: a `dangerous` report inserts nothing (no skill row, no version,
no scan row) and has no override. Otherwise the scan is stored with the
version (`SkillVersionScan`). Approving a `warn` version needs the owner's
acknowledgement of the current scan's id (`acknowledged_scan`); before
approving, a version without a scan under the current `SCANNER_VERSION` is
re-scanned (stored text, `raw=False`).

Nothing is deleted: skills and versions are archived. Every transition
writes an audit row with ids and hashes only, never content
(`skills.version.proposed` / `.approved` / `.rejected` / `.superseded`,
`skills.skill.archived` / `.restored`). Inside an unattended run every
owner service here is refused (`skill_decision` / `skill_write`).
"""

from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from audit.services import record_audit
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from skills import scanner
from skills.models import (
    InstructionSkill,
    InstructionSkillVersion,
    SkillCuratorRun,
    SkillVersionScan,
)
from skills.skill_md import (
    ParsedSkill,
    SkillBundleError,
    SkillParseError,
    parse_skill_md,
    read_bundle,
    render_skill_md,
)

Status = InstructionSkill.Status
Decision = InstructionSkillVersion.Decision
ProposedBy = InstructionSkillVersion.ProposedBy


class SkillServiceError(Exception):
    """A refused skill write; `code` is a closed token (`core.error_codes`).
    `reason` carries the parser's own closed code where there is one."""

    code = "skill.invalid"

    def __init__(self, message="", *, reason=""):
        self.reason = reason
        super().__init__(message or self.code)


class SkillInvalid(SkillServiceError):
    code = "skill.invalid"


class SkillBundleRefused(SkillServiceError):
    code = "skill.bundle_refused"


class SkillBundleTooLarge(SkillServiceError):
    code = "skill.bundle_too_large"


class SkillHostExecutionRefused(SkillServiceError):
    code = "skill.host_execution_refused"


class SkillVersionChanged(SkillServiceError):
    code = "skill.version_changed"


class SkillInvalidState(SkillServiceError):
    code = "skill.invalid_state"


class SkillLimit(SkillServiceError):
    code = "skill.limit"


class SkillNameMismatch(SkillServiceError):
    code = "skill.name_mismatch"


class SkillScanDangerous(SkillServiceError):
    """The static scanner found a dangerous pattern (Phase 18 D2): nothing
    was inserted, and nothing can insert it. `report` carries the findings
    (rule, file, line, excerpt) the owner is shown."""

    code = "skill.scan_dangerous"

    def __init__(self, message="", *, report=None):
        super().__init__(
            message or "The skill text holds a dangerous pattern; rewrite it.",
            reason="scan_dangerous",
        )
        self.report = report


class SkillScanUnacknowledged(SkillServiceError):
    """A `warn` scan the owner has not acknowledged (or a stale scan id).
    `version` and `scan` are the version and the scan to acknowledge."""

    code = "skill.scan_unacknowledged"

    def __init__(self, message="", *, version=None, scan=None):
        super().__init__(message or "Read the scan warnings and acknowledge them first.")
        self.version = version
        self.scan = scan


@dataclass(frozen=True)
class ScanAcknowledgementRequired:
    """`edit_and_approve`'s answer for a `warn` edit: the new version was
    inserted `pending` with its scan (committed) and waits for the owner's
    approval with `acknowledged_scan` (the view answers 409
    `skill.scan_unacknowledged` with both ids)."""

    version: InstructionSkillVersion
    scan: SkillVersionScan


class SkillPermissionDenied(Exception):
    """Not the owner over the web (`owner_required` / `channel_forbidden`,
    the generic `core.owner_web` codes)."""

    def __init__(self, message, code="owner_required"):
        self.code = code
        super().__init__(message)


_BUNDLE_ERRORS = {
    "bundle_refused": SkillBundleRefused,
    "bundle_too_large": SkillBundleTooLarge,
    "host_execution_refused": SkillHostExecutionRefused,
}


def _require_owner(*, actor, workspace, channel):
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise SkillPermissionDenied(str(exc), code=exc.code) from None


def _audit(action, *, actor, workspace, resource, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type="human" if actor is not None else "system",
        workspace=workspace,
        resource=resource,
        metadata=metadata,
    )


def _version_meta(version):
    return {
        "skill_id": str(version.skill_id),
        "version_id": str(version.pk),
        "version": version.version,
        "sha256": version.content_sha256,
    }


def parse_text(text, *, references=None, third_party_refs=frozenset()) -> ParsedSkill:
    """Parse one SKILL.md text. `references` (a machine patch inheriting the
    current version's reference files, Phase 18 D3) are scanned and parsed
    with it; `third_party_refs` names those holding third-party text."""
    try:
        return parse_skill_md(text, references=references, third_party_refs=third_party_refs)
    except SkillParseError as exc:
        raise SkillInvalid(str(exc), reason=exc.code) from None


def parse_upload(data, *, filename) -> ParsedSkill:
    try:
        return read_bundle(data, filename=filename)
    except SkillBundleError as exc:
        raise _BUNDLE_ERRORS.get(exc.code, SkillBundleRefused)(str(exc), reason=exc.code) from None
    except SkillParseError as exc:
        raise SkillInvalid(str(exc), reason=exc.code) from None


def lock_workspace(workspace):
    # Serialize skill writes per workspace so caps and version numbers see
    # every committed row.
    type(workspace).objects.select_for_update().filter(pk=workspace.pk).first()


# --- scans (Phase 18 D2) ----------------------------------------------------------


def scan_stored(version) -> scanner.ScanReport:
    """The current rules over a stored version's text (`raw=False`: stored
    text is already stripped of invisible characters). Line numbers refer
    to the rendered SKILL.md the editor shows.

    Seam (`feat/p18-learn`): an `origin=learn` version's untrusted reference
    paths are to be passed as `third_party` here."""
    files = {scanner.SKILL_FILE: render_skill_md(version.front_matter or {}, version.body or "")}
    files.update(version.references or {})
    return scanner.scan(files, raw=False, max_lines=int(settings.SKILLS_SCAN_MAX_LINES))


def _record_scan(version, report):
    scan, _ = SkillVersionScan.objects.get_or_create(
        version=version,
        scanner_version=report.scanner_version,
        defaults={
            "workspace_id": version.workspace_id,
            "verdict": report.verdict,
            "findings": report.findings_payload(),
        },
    )
    return scan


def latest_scan(version):
    return SkillVersionScan.objects.filter(version=version).order_by("-created_at").first()


def ensure_current_scan(version):
    """The version's scan under the current `SCANNER_VERSION`, written now
    (from the stored text) when missing."""
    existing = SkillVersionScan.objects.filter(
        version=version, scanner_version=scanner.SCANNER_VERSION
    ).first()
    if existing is not None:
        return existing
    return _record_scan(version, scan_stored(version))


def audit_scan_refused(*, workspace, actor, report, proposed_by, skill_name):
    """Written outside the refused transaction (which inserted nothing):
    rule ids and counts only, never the text or an excerpt."""
    _audit(
        "skills.version.scan_refused",
        actor=actor,
        workspace=workspace,
        resource=None,
        proposed_by=proposed_by,
        skill_name=skill_name,
        scanner_version=report.scanner_version if report else scanner.SCANNER_VERSION,
        rules=report.rule_counts() if report else {},
    )


def scan_usable_versions():
    """The `skills.tasks.scan_usable` beat: a scan row for every usable
    (active or stale) skill's current version lacking one under the current
    `SCANNER_VERSION` (a rule bump). Never changes a skill: a version that
    turns `dangerous` is skipped by every turn until the owner archives the
    skill or approves a clean edit. Returns counts."""
    counts = {"scanned": 0, "clean": 0, "warn": 0, "dangerous": 0}
    versions = InstructionSkillVersion.objects.filter(
        pk__in=InstructionSkill.objects.filter(
            status__in=[Status.ACTIVE, Status.STALE], current_version__isnull=False
        ).values("current_version_id")
    ).exclude(scans__scanner_version=scanner.SCANNER_VERSION)
    for version in versions.iterator():
        scan = _record_scan(version, scan_stored(version))
        counts["scanned"] += 1
        counts[scan.verdict] = counts.get(scan.verdict, 0) + 1
    return counts


def active_count(workspace):
    return InstructionSkill.objects.filter(
        workspace=workspace, status__in=[Status.ACTIVE, Status.STALE]
    ).count()


def create_version(
    *,
    workspace,
    parsed: ParsedSkill,
    proposed_by,
    origin,
    actor=None,
    provenance=None,
    skill=None,
):
    """Insert one `pending` version (the shared write behind the owner
    services and `skills.ports`). Caller holds the workspace lock. An
    earlier pending version of the same skill is `superseded` (one pending
    proposal per skill); the same content as the pending one is returned
    as is.

    Phase 18 D2: the scan is checked **first**, before any lookup or
    insert -- a `dangerous` report raises `SkillScanDangerous` and nothing
    is written. The scan is stored with the version."""
    report = parsed.scan
    if report is None:
        # A `ParsedSkill` built outside the parser: scan what will be stored.
        report = scanner.scan(
            {scanner.SKILL_FILE: parsed.render(), **dict(parsed.references)},
            raw=False,
            max_lines=int(settings.SKILLS_SCAN_MAX_LINES),
        )
    if report.dangerous:
        raise SkillScanDangerous(report=report)
    if skill is None:
        skill = InstructionSkill.objects.filter(workspace=workspace, name=parsed.name).first()
    elif skill.name != parsed.name:
        raise SkillNameMismatch("A skill's name cannot change; propose a new skill.")
    if skill is not None and skill.status == Status.ARCHIVED:
        raise SkillInvalidState("Restore the archived skill before proposing a new version.")
    created_skill = skill is None
    if created_skill:
        skill = InstructionSkill.objects.create(
            workspace=workspace,
            name=parsed.name,
            status=Status.PROPOSED,
            origin=origin,
            created_by=actor,
        )
    sha = parsed.content_sha256
    pending = list(
        InstructionSkillVersion.objects.filter(skill=skill, decision=Decision.PENDING).order_by(
            "version"
        )
    )
    for previous in pending:
        if previous.content_sha256 == sha and previous.proposed_by == proposed_by:
            return previous
    current = skill.current_version
    if current is not None and current.content_sha256 == sha:
        raise SkillInvalidState("This exact version is already in use.")
    last = (
        InstructionSkillVersion.objects.filter(skill=skill)
        .order_by("-version")
        .values_list("version", flat=True)
        .first()
    )
    version = InstructionSkillVersion.objects.create(
        workspace=workspace,
        skill=skill,
        version=(last or 0) + 1,
        front_matter=parsed.front_matter,
        body=parsed.body,
        references=dict(parsed.references),
        content_sha256=sha,
        proposed_by=proposed_by,
        provenance=dict(provenance or {}),
        created_by=actor,
    )
    _record_scan(version, report)
    now = timezone.now()
    for previous in pending:
        previous.decision = Decision.SUPERSEDED
        previous.decided_at = now
        previous.save(update_fields=["decision", "decided_at", "updated_at"])
        _audit(
            "skills.version.superseded",
            actor=actor,
            workspace=workspace,
            resource=previous,
            **_version_meta(previous),
            by_version_id=str(version.pk),
        )
    if skill.status == Status.REJECTED:
        skill.status = Status.PROPOSED
        skill.save(update_fields=["status", "updated_at"])
    _audit(
        "skills.version.proposed",
        actor=actor,
        workspace=workspace,
        resource=version,
        **_version_meta(version),
        proposed_by=proposed_by,
        new_skill=created_skill,
    )
    return version


def propose_from_owner(*, actor, channel, workspace, parsed: ParsedSkill, origin, skill=None):
    """The owner proposes a version (an upload, or text typed in the
    editor). It stays `pending` until the owner approves that exact hash."""
    deny_if_unattended("skill_write")
    _require_owner(actor=actor, workspace=workspace, channel=channel)
    try:
        with transaction.atomic():
            lock_workspace(workspace)
            return create_version(
                workspace=workspace,
                parsed=parsed,
                proposed_by=ProposedBy.OWNER,
                origin=origin,
                actor=actor,
                skill=skill,
            )
    except SkillScanDangerous as exc:
        audit_scan_refused(
            workspace=workspace,
            actor=actor,
            report=exc.report,
            proposed_by=ProposedBy.OWNER,
            skill_name=parsed.name,
        )
        raise


def _locked_version(version):
    return (
        InstructionSkillVersion.objects.select_for_update()
        .select_related("skill", "workspace")
        .get(pk=version.pk)
    )


def _approve_locked(*, actor, version, now):
    skill = InstructionSkill.objects.select_for_update().get(pk=version.skill_id)
    if skill.status == Status.ARCHIVED:
        raise SkillInvalidState("Restore the archived skill first.")
    if skill.status not in (Status.ACTIVE, Status.STALE) and active_count(version.workspace) >= int(
        settings.SKILLS_MAX_ACTIVE
    ):
        raise SkillLimit(f"At most {settings.SKILLS_MAX_ACTIVE} active skills per workspace.")
    version.decision = Decision.APPROVED
    version.decided_by = actor
    version.decided_at = now
    version.save(update_fields=["decision", "decided_by", "decided_at", "updated_at"])
    skill.current_version = version
    skill.status = Status.ACTIVE
    skill.save(update_fields=["current_version", "status", "updated_at"])
    version.skill = skill
    _audit(
        "skills.version.approved",
        actor=actor,
        workspace=version.workspace,
        resource=version,
        **_version_meta(version),
    )
    return version


def _check_pending(version, expected_sha256):
    if version.decision != Decision.PENDING:
        raise SkillInvalidState("This version was already decided.")
    if not expected_sha256 or version.content_sha256 != expected_sha256:
        raise SkillVersionChanged("This version changed since it was shown; reload it.")


def report_of(scan) -> scanner.ScanReport:
    """A stored scan row as a `ScanReport` (for an error body)."""
    findings = tuple(
        scanner.Finding(
            str(item.get("rule", "")),
            str(item.get("severity", "")),
            str(item.get("file", "")),
            int(item.get("line") or 0),
            str(item.get("excerpt", "")),
        )
        for item in (scan.findings or [])
        if isinstance(item, dict)
    )
    return scanner.ScanReport(
        verdict=scan.verdict, findings=findings, scanner_version=scan.scanner_version
    )


def _scan_refusal(version, scan, acknowledged_scan):
    """None when `scan` lets the owner approve `version`, else the error to
    raise **after** the transaction commits (a new scan row survives)."""
    if scan.verdict == SkillVersionScan.Verdict.DANGEROUS:
        return SkillScanDangerous(
            "The current scan rules find a dangerous pattern; edit or reject this version.",
            report=report_of(scan),
        )
    if scan.verdict == SkillVersionScan.Verdict.WARN and str(acknowledged_scan or "") != str(
        scan.pk
    ):
        return SkillScanUnacknowledged(version=version, scan=scan)
    return None


def approve_version(*, actor, channel, version, expected_sha256, acknowledged_scan=None):
    """The owner approves one pending version, by the hash they were
    shown. The skill becomes `active` with this version current.

    Phase 18 D2: the version's scan under the current rules is read (or
    computed from the stored text and stored); `dangerous` refuses, and a
    `warn` scan needs `acknowledged_scan` == that scan's id (a stale or
    missing id is `skill.scan_unacknowledged`)."""
    deny_if_unattended("skill_decision")
    _require_owner(actor=actor, workspace=version.workspace, channel=channel)
    with transaction.atomic():
        lock_workspace(version.workspace)
        locked = _locked_version(version)
        _check_pending(locked, expected_sha256)
        refusal = _scan_refusal(locked, ensure_current_scan(locked), acknowledged_scan)
        if refusal is None:
            return _approve_locked(actor=actor, version=locked, now=timezone.now())
    # Raised after the commit: a scan row written just now is kept, and its
    # id is what the owner acknowledges next.
    raise refusal


def edit_and_approve(*, actor, channel, version, expected_sha256, text):
    """The owner edits a pending version and approves the edit: a new
    version (proposed by the owner) is inserted and approved; the edited
    one is `superseded`. The name cannot change.

    Phase 18 D2: the edited text is parsed and scanned first. `dangerous`
    raises `SkillScanDangerous` and inserts nothing. `clean` is inserted and
    approved in one step. `warn` inserts the new version `pending` with its
    scan, commits, and **returns** `ScanAcknowledgementRequired` -- never an
    exception inside the transaction, so the pending version survives; the
    owner then approves it with `acknowledged_scan`."""
    deny_if_unattended("skill_decision")
    _require_owner(actor=actor, workspace=version.workspace, channel=channel)
    parsed = parse_text(text)
    if parsed.scan is not None and parsed.scan.dangerous:
        audit_scan_refused(
            workspace=version.workspace,
            actor=actor,
            report=parsed.scan,
            proposed_by=ProposedBy.OWNER,
            skill_name=parsed.name,
        )
        raise SkillScanDangerous(report=parsed.scan)
    with transaction.atomic():
        lock_workspace(version.workspace)
        locked = _locked_version(version)
        _check_pending(locked, expected_sha256)
        if parsed.name != locked.skill.name:
            raise SkillNameMismatch("A skill's name cannot change; propose a new skill.")
        if parsed.content_sha256 == locked.content_sha256:
            target = locked
        else:
            target = create_version(
                workspace=locked.workspace,
                parsed=parsed,
                proposed_by=ProposedBy.OWNER,
                origin=locked.skill.origin,
                actor=actor,
                skill=locked.skill,
                provenance={
                    "edited_from": str(locked.pk),
                    "edited_from_sha256": locked.content_sha256,
                },
            )
        scan = ensure_current_scan(target)
        refusal = _scan_refusal(target, scan, None)
        if refusal is None:
            return _approve_locked(actor=actor, version=target, now=timezone.now())
        if isinstance(refusal, SkillScanUnacknowledged):
            return ScanAcknowledgementRequired(version=target, scan=scan)
    # Only a stored version re-scanned dangerous under newer rules reaches
    # here (an unchanged text): nothing new was inserted.
    raise refusal


def reject_version(*, actor, channel, version, expected_sha256=None):
    """The owner rejects one pending version. A skill with no approved
    version becomes `rejected`; an active skill keeps its current one."""
    deny_if_unattended("skill_decision")
    _require_owner(actor=actor, workspace=version.workspace, channel=channel)
    with transaction.atomic():
        lock_workspace(version.workspace)
        locked = _locked_version(version)
        if locked.decision != Decision.PENDING:
            raise SkillInvalidState("This version was already decided.")
        if expected_sha256 and expected_sha256 != locked.content_sha256:
            raise SkillVersionChanged("This version changed since it was shown; reload it.")
        locked.decision = Decision.REJECTED
        locked.decided_by = actor
        locked.decided_at = timezone.now()
        locked.save(update_fields=["decision", "decided_by", "decided_at", "updated_at"])
        skill = InstructionSkill.objects.select_for_update().get(pk=locked.skill_id)
        if skill.current_version_id is None and skill.status == Status.PROPOSED:
            skill.status = Status.REJECTED
            skill.save(update_fields=["status", "updated_at"])
        _audit(
            "skills.version.rejected",
            actor=actor,
            workspace=locked.workspace,
            resource=locked,
            **_version_meta(locked),
        )
        return locked


def archive_skill(*, actor, channel, skill):
    """The owner archives an active or stale skill (one click, reversible
    with `restore_skill`). It is no longer offered to any turn."""
    deny_if_unattended("skill_decision")
    _require_owner(actor=actor, workspace=skill.workspace, channel=channel)
    with transaction.atomic():
        lock_workspace(skill.workspace)
        locked = InstructionSkill.objects.select_for_update().get(pk=skill.pk)
        if locked.status not in (Status.ACTIVE, Status.STALE):
            raise SkillInvalidState("Only an active or stale skill can be archived.")
        previous = locked.status
        locked.status = Status.ARCHIVED
        locked.save(update_fields=["status", "updated_at"])
        _audit(
            "skills.skill.archived",
            actor=actor,
            workspace=locked.workspace,
            resource=locked,
            skill_id=str(locked.pk),
            previous=previous,
            version_id=str(locked.current_version_id or ""),
        )
        return locked


def restore_skill(*, actor, channel, skill):
    """The owner restores an archived skill to `active` (its approved
    current version), within the active cap."""
    deny_if_unattended("skill_decision")
    _require_owner(actor=actor, workspace=skill.workspace, channel=channel)
    with transaction.atomic():
        lock_workspace(skill.workspace)
        locked = InstructionSkill.objects.select_for_update().get(pk=skill.pk)
        if locked.status != Status.ARCHIVED or locked.current_version_id is None:
            raise SkillInvalidState("Only an archived skill with an approved version.")
        if active_count(locked.workspace) >= int(settings.SKILLS_MAX_ACTIVE):
            raise SkillLimit(f"At most {settings.SKILLS_MAX_ACTIVE} active skills per workspace.")
        locked.status = Status.ACTIVE
        locked.save(update_fields=["status", "updated_at"])
        _audit(
            "skills.skill.restored",
            actor=actor,
            workspace=locked.workspace,
            resource=locked,
            skill_id=str(locked.pk),
            version_id=str(locked.current_version_id),
        )
        return locked


def dismiss_archive_suggestion(*, actor, channel, run, skill_id):
    """The owner dismisses one open archive suggestion of a curator run
    (D16). The skill itself is untouched; archiving it is the separate
    one-click `archive_skill`."""
    deny_if_unattended("skill_decision")
    _require_owner(actor=actor, workspace=run.workspace, channel=channel)
    with transaction.atomic():
        locked = SkillCuratorRun.objects.select_for_update().get(pk=run.pk)
        suggestions = [dict(s) for s in (locked.archive_suggestions or [])]
        match = next(
            (
                s
                for s in suggestions
                if s.get("skill_id") == str(skill_id) and not s.get("dismissed")
            ),
            None,
        )
        if match is None:
            raise SkillInvalidState("No open archive suggestion for this skill.")
        match["dismissed"] = True
        locked.archive_suggestions = suggestions
        locked.save(update_fields=["archive_suggestions", "updated_at"])
        _audit(
            "skills.curator.suggestion_dismissed",
            actor=actor,
            workspace=locked.workspace,
            resource=locked,
            run_id=str(locked.pk),
            skill_id=str(skill_id),
            reason=match.get("reason", ""),
        )
        return locked


def record_use(skill_id, *, now=None):
    """Usage telemetry (the curator's input, D15/D16): one counter bump
    and the last-used time, and a `stale` skill becomes `active` again (D16:
    "a stale skill used again becomes active"; metadata, audited as
    `skills.skill.reactivated`). The only writes a turn's skill use makes."""
    now = now or timezone.now()
    InstructionSkill.objects.filter(pk=skill_id).update(
        use_count=F("use_count") + 1, last_used_at=now
    )
    if InstructionSkill.objects.filter(pk=skill_id, status=Status.STALE).update(
        status=Status.ACTIVE, updated_at=now
    ):
        skill = InstructionSkill.objects.select_related("workspace").get(pk=skill_id)
        _audit(
            "skills.skill.reactivated",
            actor=None,
            workspace=skill.workspace,
            resource=skill,
            skill_id=str(skill.pk),
            previous=Status.STALE,
            version_id=str(skill.current_version_id or ""),
            source="use",
        )

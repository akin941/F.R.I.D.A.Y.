"""Workshop services (Phase 7 brief D2, D4, D7, D10): builds, immutable
versions, revert, the shelf, trash/restore, retention and the status
summary. Branch 2a adds the gateway calls on top of `create_build`,
`create_build_version` and `create_change_version`.

Every owner action checks the installation owner, a person, over the web,
in their own **personal** workspace (`core.owner_web`, the `media`
precedent) and refuses inside an unattended run. Owner deletes are
reversible trash moves (ADR-009); the only hard delete is the retention
purge `TRASH_RETENTION_DAYS` after the trash move. Audit rows carry ids,
numbers and codes -- never a prompt, a title or a label text.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max, Sum
from django.utils import timezone

from ai_core.models import ModelUsage
from apps.modules.workshop import spec as spec_module
from apps.modules.workshop.models import (
    DEFAULT_TITLE,
    ProviderClass,
    WorkshopBuild,
    WorkshopCall,
    WorkshopVersion,
)
from audit.models import AuditLog
from audit.services import record_audit
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from workspaces.models import Workspace

PURPOSES = (
    "workshop.classify",
    "workshop.change",
    "workshop.build",
    "workshop.build_from_image",
)


# --- errors (brief D8: branch 1 codes) --------------------------------------


class WorkshopError(Exception):
    """A request outside the Workshop's rules -> 400."""

    code = "invalid"
    status = 400

    def __init__(self, message="", reason="", path=""):
        self.reason = reason
        self.path = path
        super().__init__(message or self.__class__.__doc__ or "")


class WorkshopPermissionDenied(WorkshopError):
    """Only the owner, over the web, in their personal workspace -> 403.
    The code is the owner check's own (`channel_forbidden`,
    `owner_required`) or `permission_denied` with reason `personal_only`."""

    code = "permission_denied"
    status = 403

    def __init__(self, message="", reason="", code=None):
        super().__init__(message, reason=reason)
        if code:
            self.code = code


class WorkshopInvalidOutput(WorkshopError):
    """The spec or patch broke the part-stream rules (D3/D4)."""

    code = "workshop_invalid_output"


class WorkshopNoChange(WorkshopError):
    """Nothing to change: a revert to the current version, an empty patch."""

    code = "workshop_no_change"


class WorkshopStaleBase(WorkshopError):
    """The build's current version moved since the change was requested."""

    code = "workshop_stale_base"
    status = 409


class WorkshopVersionLimit(WorkshopError):
    """The build has WORKSHOP_MAX_VERSIONS_PER_BUILD versions already."""

    code = "workshop_version_limit"


class WorkshopBusy(WorkshopError):
    """A Workshop call is in flight (one per workspace)."""

    code = "workshop_busy"
    status = 409


class WorkshopInvalidTransition(WorkshopError):
    """The build is not in a state that allows this."""

    code = "invalid"


# --- limits, owner check, helpers --------------------------------------------


def limits():
    return spec_module.Limits(
        max_parts=int(settings.WORKSHOP_MAX_PARTS),
        max_depth=int(settings.WORKSHOP_MAX_DEPTH),
        max_triangles=int(settings.WORKSHOP_MAX_TRIANGLES),
        max_spec_bytes=int(settings.WORKSHOP_MAX_SPEC_BYTES),
        max_output_bytes=int(settings.WORKSHOP_MAX_OUTPUT_BYTES),
        max_label_chars=int(settings.WORKSHOP_MAX_LABEL_CHARS),
        max_patch_ops=int(settings.WORKSHOP_MAX_PATCH_OPS),
    )


def require_owner(*, actor, workspace, channel):
    deny_if_unattended("workshop_write")
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise WorkshopPermissionDenied(str(exc), reason=exc.code, code=exc.code) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise WorkshopPermissionDenied(
            "Workshop builds live in the personal workspace only.", reason="personal_only"
        )


def personal_only_error():
    return WorkshopPermissionDenied(
        "Workshop builds live in the personal workspace only.", reason="personal_only"
    )


def _references():
    """`apps.modules.workshop.references` (Phase 7b D8), imported late: it
    builds on this module's errors and owner check."""
    from apps.modules.workshop import references

    return references


def in_flight_calls(workspace):
    return WorkshopCall.objects.filter(workspace=workspace, status__in=WorkshopCall.IN_FLIGHT)


def _audit(build, action, actor, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=build.workspace,
        resource=build,
        metadata={"build_id": str(build.pk), **metadata},
    )


def _locked(build, *, trashed=False):
    row = (
        WorkshopBuild.all_objects.select_for_update(of=("self",))
        .filter(pk=build.pk, workspace=build.workspace, deleted_at__isnull=not trashed)
        .select_related("workspace", "current_version")
        .first()
    )
    if row is None:
        raise WorkshopInvalidTransition(
            "The build is in the trash." if not trashed else "The build is not in the trash."
        )
    return row


def build_title(text):
    """The text rules (D3) for an owner-edited build title."""
    try:
        return spec_module.normalize_text(text, spec_module.TITLE_MAX_CHARS, "$.title")
    except spec_module.SpecError as exc:
        raise WorkshopError("The title breaks the text rules.", reason=exc.reason) from exc


# --- builds and versions ------------------------------------------------------


@transaction.atomic
def create_build(*, actor, workspace, channel, provider_class="any"):
    """A new, unfinished build (no version yet). Branch 2a creates it when
    the owner's first `build` call is requested, so every call of it --
    failed ones included -- lands on its receipt."""
    require_owner(actor=actor, workspace=workspace, channel=channel)
    if provider_class not in ProviderClass.values:
        raise WorkshopError("Unknown provider class.", reason="provider_class")
    build = WorkshopBuild.objects.create(
        workspace=workspace, created_by=actor, provider_class=provider_class, title=DEFAULT_TITLE
    )
    _audit(build, "workshop.build_created", actor, provider_class=provider_class)
    return build


def _next_number(build):
    count = build.versions.count()
    if count >= int(settings.WORKSHOP_MAX_VERSIONS_PER_BUILD):
        raise WorkshopVersionLimit("This build has reached its version limit.")
    highest = build.versions.aggregate(top=Max("number"))["top"] or 0
    return highest + 1


def _store_version(build, *, spec, origin, parent=None, instruction="", call=None, actor=None):
    """Write version n+1 of a LOCKED build and point `current_version` at
    it. `spec` must already be validated."""
    version = WorkshopVersion.objects.create(
        workspace=build.workspace,
        build=build,
        number=_next_number(build),
        spec=spec,
        spec_sha256=spec_module.spec_sha256(spec),
        origin=origin,
        parent=parent,
        instruction=instruction,
        call=call,
        part_count=len(spec["parts"]),
        triangle_count=spec_module.spec_triangles(spec),
    )
    build.current_version = version
    fields = ["current_version", "updated_at"]
    if origin == WorkshopVersion.Origin.BUILD and build.title == DEFAULT_TITLE:
        build.title = spec["title"]
        fields.append("title")
    build.save(update_fields=fields)
    _audit(
        build,
        "workshop.version_created",
        actor,
        origin=origin,
        number=version.number,
        version_id=str(version.pk),
    )
    return version


def validated(spec):
    """A parsed spec -> the validated spec, or WorkshopInvalidOutput."""
    try:
        return spec_module.validate_spec(spec, limits())
    except spec_module.SpecError as exc:
        raise WorkshopInvalidOutput(
            "The spec breaks the part-stream rules.", reason=exc.reason, path=exc.path
        ) from exc


@transaction.atomic
def create_build_version(*, build, spec, actor=None, instruction="", call=None):
    """Store a validated part stream as a new `build` version (the first
    version of a new build, branch 2a's `workshop.build` result)."""
    clean = validated(spec)
    row = _locked(build)
    return _store_version(
        row,
        spec=clean,
        origin=WorkshopVersion.Origin.BUILD,
        instruction=instruction,
        call=call,
        actor=actor,
    )


@transaction.atomic
def create_change_version(*, build, base_version, patch, actor=None, instruction="", call=None):
    """Apply a parsed patch (D4) to `base_version` and store the result as
    version n+1 (`origin=change`). Refused `workshop_stale_base` when the
    build's current version is no longer the base (another tab reverted);
    `workshop_no_change` for an empty patch; `workshop_invalid_output` for
    any patch or result violation. Nothing is stored on a refusal."""
    row = _locked(build)
    if base_version.build_id != row.pk or row.current_version_id != base_version.pk:
        raise WorkshopStaleBase("The build changed since this change was requested.")
    try:
        result = spec_module.apply_patch(base_version.spec, patch, limits())
    except spec_module.NoChange as exc:
        raise WorkshopNoChange(str(exc)) from exc
    except spec_module.SpecError as exc:
        raise WorkshopInvalidOutput(
            "The patch breaks the part-stream rules.", reason=exc.reason, path=exc.path
        ) from exc
    return _store_version(
        row,
        spec=result,
        origin=WorkshopVersion.Origin.CHANGE,
        parent=base_version,
        instruction=instruction,
        call=call,
        actor=actor,
    )


@transaction.atomic
def revert(*, build, number, actor, channel):
    """A new version copying version `number` (zero model calls; D10).
    Reverting to the current version -- or to a version whose spec the
    current one already has -- is `workshop_no_change`."""
    require_owner(actor=actor, workspace=build.workspace, channel=channel)
    row = _locked(build)
    target = row.versions.filter(number=number).first()
    if target is None:
        raise WorkshopInvalidTransition("No such version.", reason="version")
    current = row.current_version
    if current is not None and (
        current.pk == target.pk or current.spec_sha256 == target.spec_sha256
    ):
        raise WorkshopNoChange("That version is already the current one.")
    version = _store_version(
        row,
        spec=target.spec,
        origin=WorkshopVersion.Origin.REVERT,
        parent=target,
        actor=actor,
    )
    _audit(row, "workshop.reverted", actor, number=version.number, to_number=target.number)
    return version


@transaction.atomic
def update_build(*, build, actor, channel, title=None, on_shelf=None, provider_class=None):
    """The owner's edits: the title (text rules), the shelf flag and the
    build's provider class. Not audited beyond the row's own timestamps:
    reversible display preferences (the `media` keep precedent)."""
    require_owner(actor=actor, workspace=build.workspace, channel=channel)
    row = _locked(build)
    fields = []
    if title is not None:
        row.title = build_title(title)
        fields.append("title")
    if on_shelf is not None:
        row.on_shelf = bool(on_shelf)
        fields.append("on_shelf")
    if provider_class is not None:
        if provider_class not in ProviderClass.values:
            raise WorkshopError("Unknown provider class.", reason="provider_class")
        row.provider_class = provider_class
        fields.append("provider_class")
    if fields:
        row.save(update_fields=[*fields, "updated_at"])
    return row


@transaction.atomic
def trash_build(*, build, actor, channel):
    """Move to the trash (ADR-009, reversible for TRASH_RETENTION_DAYS).
    Refused `workshop_busy` while one of its calls is in flight."""
    require_owner(actor=actor, workspace=build.workspace, channel=channel)
    row = _locked(build)
    if in_flight_calls(row.workspace).filter(build=row).exists():
        raise WorkshopBusy("A call for this build is still running.")
    row.deleted_at = timezone.now()
    row.save(update_fields=["deleted_at", "updated_at"])
    _audit(row, "workshop.trashed", actor, retention_days=settings.TRASH_RETENTION_DAYS)
    _references().trash_with_build(row, deleted_at=row.deleted_at, actor=actor)
    return row


@transaction.atomic
def restore_build(*, build, actor, channel):
    """Bring a trashed build back. An unsaved build is restored to the
    shelf so the next retention sweep does not move it straight back."""
    require_owner(actor=actor, workspace=build.workspace, channel=channel)
    row = _locked(build, trashed=True)
    trashed_at = row.deleted_at
    row.deleted_at = None
    fields = ["deleted_at", "updated_at"]
    if not row.on_shelf and _last_activity(row) <= _unsaved_cutoff():
        row.on_shelf = True
        fields.append("on_shelf")
    row.save(update_fields=fields)
    _audit(row, "workshop.restored", actor, on_shelf=row.on_shelf)
    _references().restore_with_build(row, deleted_at=trashed_at, actor=actor)
    return row


# --- retention (D10) ------------------------------------------------------------


def _unsaved_cutoff(now=None):
    return (now or timezone.now()) - timedelta(days=int(settings.WORKSHOP_UNSAVED_RETENTION_DAYS))


def _last_activity(build):
    """The newest of the build's own creation, its last version and its
    last call."""
    stamps = [build.created_at]
    last_version = build.versions.aggregate(at=Max("created_at"))["at"]
    last_call = build.calls.aggregate(at=Max("created_at"))["at"]
    stamps += [stamp for stamp in (last_version, last_call) if stamp is not None]
    return max(stamps)


def expire_unsaved_builds(now=None):
    """Live builds not on the shelf whose last version or call (or, for an
    unfinished build, its creation) is older than
    WORKSHOP_UNSAVED_RETENTION_DAYS move to the trash -- never deleted
    here. A build with a call in flight is left alone. Returns how many."""
    now = now or timezone.now()
    cutoff = _unsaved_cutoff(now)
    moved = 0
    ids = list(
        WorkshopBuild.objects.filter(on_shelf=False, created_at__lt=cutoff).values_list(
            "pk", flat=True
        )
    )
    for build_id in ids:
        with transaction.atomic():
            row = (
                WorkshopBuild.all_objects.select_for_update(of=("self",))
                .filter(pk=build_id, on_shelf=False, deleted_at__isnull=True)
                .select_related("workspace")
                .first()
            )
            if row is None or _last_activity(row) >= cutoff:
                continue
            if row.calls.filter(status__in=WorkshopCall.IN_FLIGHT).exists():
                continue
            row.deleted_at = now
            row.save(update_fields=["deleted_at", "updated_at"])
            _audit(
                row,
                "workshop.trashed",
                None,
                reason="retention",
                retention_days=settings.WORKSHOP_UNSAVED_RETENTION_DAYS,
            )
            _references().trash_with_build(row, deleted_at=now, actor=None)
            moved += 1
    return moved


def _purge(build):
    """Delete one trashed build with its versions and calls (caller holds
    the transaction). Its ModelUsage rows stay: never deleted by a feature."""
    _audit(
        build,
        "workshop.purged",
        None,
        reason="retention",
        versions=build.versions.count(),
        calls=build.calls.count(),
    )
    # Phase 7b D8: the build's pictures go with it (calls keep the sha256).
    _references().purge_with_build(build)
    # `current_version` is PROTECT: unhook it before the cascade.
    WorkshopBuild.all_objects.filter(pk=build.pk).update(current_version=None)
    build.delete()


def purge_expired_trashed_builds(now=None):
    """Builds trashed more than TRASH_RETENTION_DAYS ago are deleted with
    their versions and calls (`workshop.purged`). Returns how many."""
    cutoff = (now or timezone.now()) - timedelta(days=int(settings.TRASH_RETENTION_DAYS))
    purged = 0
    ids = list(WorkshopBuild.all_objects.filter(deleted_at__lt=cutoff).values_list("pk", flat=True))
    for build_id in ids:
        with transaction.atomic():
            row = (
                WorkshopBuild.all_objects.select_for_update(of=("self",))
                .filter(pk=build_id, deleted_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is not None:
                _purge(row)
                purged += 1
    return purged


# --- status (D7 `GET status`) ----------------------------------------------------


def today_start(now=None):
    return timezone.localtime(now or timezone.now()).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def today_spent(workspace, now=None):
    """Today's (local midnight, TIME_ZONE) ModelUsage total over the three
    Workshop purposes in `workspace` -- every attempt row, the gateway's
    own accounting."""
    total = ModelUsage.objects.filter(
        workspace=workspace, purpose__in=PURPOSES, created_at__gte=today_start(now)
    ).aggregate(total=Sum("estimated_cost"))["total"]
    return total or Decimal("0")


def calls_today(workspace, now=None):
    return WorkshopCall.objects.filter(
        workspace=workspace, created_at__gte=today_start(now)
    ).count()


def caps():
    return {
        "build_usd": str(Decimal(str(settings.WORKSHOP_BUILD_CAP_USD))),
        "daily_usd": str(Decimal(str(settings.WORKSHOP_DAILY_CAP_USD))),
        "calls_per_day": int(settings.WORKSHOP_CALLS_PER_DAY),
        "max_parts": int(settings.WORKSHOP_MAX_PARTS),
        "max_triangles": int(settings.WORKSHOP_MAX_TRIANGLES),
        "max_prompt_chars": int(settings.WORKSHOP_MAX_PROMPT_CHARS),
        "max_versions_per_build": int(settings.WORKSHOP_MAX_VERSIONS_PER_BUILD),
        "unsaved_retention_days": int(settings.WORKSHOP_UNSAVED_RETENTION_DAYS),
        "trash_retention_days": int(settings.TRASH_RETENTION_DAYS),
    }


def is_in_flight_violation(exc):
    """True when `exc` is the partial unique constraint's IntegrityError
    (D2: one call in flight per workspace). Branch 2a's `POST calls` maps
    it to `WorkshopBusy`."""
    return isinstance(exc, IntegrityError) and "workshop_one_call_in_flight" in str(exc)

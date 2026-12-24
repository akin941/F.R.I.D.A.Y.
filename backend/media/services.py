"""Generated images: the owner's web actions (keep, trash, restore), the
retention and purge sweeps (ADR-009) and the read helpers the tool, the
views and preflight share (Phase 19 D7).

Owner deletes are reversible trash moves (confirm-class, ADR-009); the only
hard deletes are the gate-class `purge_trash` `image_ids` key (an approved
request, `purge_trashed_image(reason="approval")`) and the retention sweep
(`TRASH_RETENTION_DAYS` after the trash move). An image not `kept` is moved
to the trash `IMAGE_RETENTION_DAYS` after it was generated -- a trash move,
never a delete -- so it stays restorable. Friday never deletes to make room:
the storage cap refuses new cards instead.

Every queryset here that does not serve the bytes uses `.defer("image")`.

Reference images (Phase 7b D10, ADR-027 decision 6): `store_reference`
(owner, personal workspace, sanitised, storage-capped with the generated
images), their retention (`expire_references`,
`purge_expired_trashed_references`) and `read_owned_image`, the one service
through which another app may read a generated image's bytes.
"""

import hashlib
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from ai_core import budgets, metering
from ai_core import images as image_checks
from ai_core.models import AIBudget, ModelProvider
from audit.models import AuditLog
from audit.services import record_audit
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from media.models import GeneratedImage, ImageJob, ImageReference
from workspaces.models import Workspace

PURPOSE = "image.generate"
BUDGET_NAME = "image"


class MediaServiceError(Exception):
    code = "media.invalid"

    def __init__(self, message="", reason=""):
        self.reason = reason
        super().__init__(message or self.__class__.__doc__ or "")


class MediaPermissionDenied(MediaServiceError):
    """Only the owner, over the web, in their personal workspace."""

    code = "media.permission_denied"


class MediaInvalidTransition(MediaServiceError):
    """The image is not in a state that allows this."""

    code = "media.invalid_transition"


class MediaReferenceInvalid(MediaServiceError):
    """The reference picture is refused (`reason`: one of
    `ai_core.images.REASONS`)."""


class MediaStorageFull(MediaServiceError):
    """The workspace's image storage is at its cap (Friday never deletes to
    make room)."""

    def __init__(self, message=""):
        super().__init__(message, reason="storage_full")


# --- read helpers -----------------------------------------------------------


def storage_max_bytes():
    return int(settings.IMAGE_STORAGE_MAX_MB) * 1024 * 1024


def storage_used(workspace):
    """Bytes of every generated and reference image of `workspace`, trashed
    included (until purged)."""
    total = 0
    for model in (GeneratedImage, ImageReference):
        row = model.all_objects.filter(workspace=workspace).aggregate(total=Sum("size"))
        total += int(row["total"] or 0)
    return total


def storage_summary(workspace):
    return {"used_bytes": storage_used(workspace), "max_bytes": storage_max_bytes()}


def _today_start(now=None):
    return timezone.localtime(now or timezone.now()).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def images_today(workspace, now=None):
    """Images generated in `workspace` today (trashed and purged-later rows
    included while they exist) -- the `IMAGE_MAX_PER_DAY` count."""
    return GeneratedImage.all_objects.filter(
        workspace=workspace, created_at__gte=_today_start(now)
    ).count()


def candidates(provider_class, *, reference=False):
    """The image rows a card of `provider_class` could be served by right
    now, in the gateway's own selection order (`local`: L1 + L3 -- only
    local, personal-data-allowed rows; `any`: every eligible row). A metered
    row without a per-image price or ceiling is left out while the `image`
    budget is active (the gateway would skip it too). `reference` (Phase 7b
    D10): only `supports_image_reference` rows, as the gateway selects for a
    call carrying a reference picture."""
    from ai_core.gateway import InferenceGateway

    local = provider_class == "local"
    skip = None
    if budgets.budgets_for(PURPOSE):

        def skip(provider):
            return metering.unbudgetable_reason(provider, capability=ModelProvider.Capability.IMAGE)

    return list(
        InferenceGateway()._select_providers(
            capability=ModelProvider.Capability.IMAGE,
            purpose=PURPOSE,
            personal_data=local,
            local_only=local,
            skip_reason=skip,
            apply_cooldown=False,
            reference=reference,
        )
    )


def cloud_available():
    """`any` is offered only while an active, keyed CLOUD image row exists."""
    return any(metering.locality_of(row) == "cloud" for row in candidates("any"))


def estimate(rows):
    """The ceiling-based worst case of the dearest candidate (one image)."""
    return max((metering.image_estimate(row, 1) for row in rows), default=Decimal("0"))


def budget_summary():
    budget = AIBudget.objects.filter(name=BUDGET_NAME, is_active=True).first()
    if budget is None:
        return {
            "monthly_limit_usd": None,
            "daily_limit_usd": None,
            "spent_month_usd": "0",
            "left_month_usd": None,
        }
    spent = budgets.spent(budget, "monthly")
    left = None
    if budget.monthly_limit_usd is not None:
        left = max(Decimal("0"), budget.monthly_limit_usd - spent)
    return {
        "monthly_limit_usd": (
            str(budget.monthly_limit_usd) if budget.monthly_limit_usd is not None else None
        ),
        "daily_limit_usd": (
            str(budget.daily_limit_usd) if budget.daily_limit_usd is not None else None
        ),
        "spent_month_usd": str(spent),
        "left_month_usd": str(left) if left is not None else None,
    }


def expires_at(image):
    """When an un-kept, live image moves to the trash (None when kept or
    trashed)."""
    if image.kept or image.deleted_at is not None:
        return None
    return image.created_at + timedelta(days=int(settings.IMAGE_RETENTION_DAYS))


def purge_at(image):
    if image.deleted_at is None:
        return None
    return image.deleted_at + timedelta(days=int(settings.TRASH_RETENTION_DAYS))


# --- owner actions (web, personal workspace) --------------------------------


def _require_owner(*, actor, workspace, channel):
    deny_if_unattended("media_write")
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise MediaPermissionDenied(str(exc), reason=exc.code) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise MediaPermissionDenied(
            "Generated images live in the personal workspace only.", reason="personal_only"
        )


def _locked(image, *, trashed):
    row = (
        GeneratedImage.all_objects.select_for_update(of=("self",))
        .defer("image")
        .filter(pk=image.pk, workspace=image.workspace, deleted_at__isnull=not trashed)
        .select_related("workspace")
        .first()
    )
    if row is None:
        raise MediaInvalidTransition(
            "The image is in the trash." if not trashed else "The image is not in the trash."
        )
    return row


def _audit(row, action, actor, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=row.workspace,
        resource=row,
        metadata={
            "image_id": str(row.pk),
            "job_id": str(row.job_id),
            "sha256": row.sha256,
            "bytes": row.size,
            **metadata,
        },
    )


@transaction.atomic
def set_kept(*, image, actor, channel, kept):
    """Keep (never auto-expire) or release an image. Not audited: a
    reversible display preference, like a pin."""
    _require_owner(actor=actor, workspace=image.workspace, channel=channel)
    row = _locked(image, trashed=False)
    if row.kept != bool(kept):
        row.kept = bool(kept)
        row.save(update_fields=["kept", "updated_at"])
    return row


@transaction.atomic
def trash_image(*, image, actor, channel):
    """Move to the trash (ADR-009, reversible for TRASH_RETENTION_DAYS)."""
    _require_owner(actor=actor, workspace=image.workspace, channel=channel)
    row = _locked(image, trashed=False)
    row.deleted_at = timezone.now()
    row.save(update_fields=["deleted_at", "updated_at"])
    _audit(row, "media.image_trashed", actor, retention_days=settings.TRASH_RETENTION_DAYS)
    return row


@transaction.atomic
def restore_image(*, image, actor, channel):
    """Bring a trashed image back. A restored image counts from its
    generation date again; one already past `IMAGE_RETENTION_DAYS` is marked
    `kept` so the next sweep does not move it straight back."""
    _require_owner(actor=actor, workspace=image.workspace, channel=channel)
    row = _locked(image, trashed=True)
    row.deleted_at = None
    fields = ["deleted_at", "updated_at"]
    cutoff = timezone.now() - timedelta(days=int(settings.IMAGE_RETENTION_DAYS))
    if not row.kept and row.created_at <= cutoff:
        row.kept = True
        fields.append("kept")
    row.save(update_fields=fields)
    _audit(row, "media.image_restored", actor, kept=row.kept)
    return row


# --- sweeps and the gate-class purge ----------------------------------------


def expire_images(now=None):
    """Retention (daily): an image not `kept`, generated more than
    `IMAGE_RETENTION_DAYS` ago, moves to the trash -- never deleted here.
    Each move is audited `media.image_expired`. Returns how many."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=int(settings.IMAGE_RETENTION_DAYS))
    moved = 0
    ids = list(
        GeneratedImage.objects.filter(kept=False, created_at__lt=cutoff).values_list(
            "pk", flat=True
        )
    )
    for image_id in ids:
        with transaction.atomic():
            row = (
                GeneratedImage.all_objects.select_for_update(of=("self",))
                .defer("image")
                .filter(pk=image_id, kept=False, deleted_at__isnull=True, created_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is None:
                continue
            row.deleted_at = now
            row.save(update_fields=["deleted_at", "updated_at"])
            _audit(row, "media.image_expired", None, retention_days=settings.IMAGE_RETENTION_DAYS)
            moved += 1
    return moved


def purgeable_images(workspace):
    """Trashed images of `workspace` (the `purge_trash` `image_ids` key)."""
    return GeneratedImage.all_objects.filter(workspace=workspace, deleted_at__isnull=False).defer(
        "image"
    )


def purge_trashed_image(image, *, reason, actor=None, approval_request_id=None):
    """Permanently delete one trashed image (ADR-009): only from the
    retention sweep (`reason="retention"`) or an approved `purge_trash`
    request (`reason="approval"`). Caller holds the transaction. A row that
    is no longer trashed (restored meanwhile) is left alone."""
    deny_if_unattended("media_write")
    if image.deleted_at is None:
        return False
    _audit(
        image,
        "media.image_purged",
        actor,
        reason=reason,
        approval_request_id=approval_request_id or "",
    )
    image.delete()
    return True


def purge_expired_trashed_images(now=None):
    """Retention: purge images trashed more than TRASH_RETENTION_DAYS ago."""
    cutoff = (now or timezone.now()) - timedelta(days=settings.TRASH_RETENTION_DAYS)
    purged = 0
    ids = list(
        GeneratedImage.all_objects.filter(deleted_at__lt=cutoff).values_list("pk", flat=True)
    )
    for image_id in ids:
        with transaction.atomic():
            row = (
                GeneratedImage.all_objects.select_for_update(of=("self",))
                .defer("image")
                .filter(pk=image_id, deleted_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is not None and purge_trashed_image(row, reason="retention"):
                purged += 1
    return purged


# --- reference images (Phase 7b D10) ----------------------------------------


def _reference_audit(row, action, actor, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=row.workspace,
        resource=row,
        metadata={
            "reference_id": str(row.pk),
            "sha256": row.sha256,
            "bytes": row.size,
            "source": row.source,
            **metadata,
        },
    )


def store_reference(*, workspace, actor, data, source):
    """Sanitise `data` (PNG/JPEG through `ai_core.images.sanitize_input`:
    metadata dropped, nothing decoded) and store it as a live
    `ImageReference` of `workspace`. The workspace owner in their personal
    workspace only (`MediaPermissionDenied`); never inside an unattended run.
    Refused `MediaReferenceInvalid(reason)` for anything the closed grammar
    does not keep, and `MediaStorageFull` when it would take the workspace's
    images past `IMAGE_STORAGE_MAX_MB` -- Friday never deletes to make room.
    A caller that pairs it with a card holds the outer transaction (a
    refused card then leaves no reference). Audited `media.reference_stored`
    (sha256, size, source -- never the bytes)."""
    deny_if_unattended("media_write")
    if workspace is None or workspace.type != Workspace.Type.PERSONAL:
        raise MediaPermissionDenied(
            "Reference images live in the personal workspace only.", reason="personal_only"
        )
    if getattr(actor, "pk", None) is None or workspace.owner_id != actor.pk:
        raise MediaPermissionDenied("Only the workspace owner may store a reference image.")
    if source not in ImageReference.Source.values:
        raise MediaServiceError("Unknown reference source.", reason="invalid_source")
    try:
        clean, info = image_checks.sanitize_input(data)
    except image_checks.InvalidImage as exc:
        raise MediaReferenceInvalid("The reference picture is refused.", reason=exc.reason) from exc
    with transaction.atomic():
        # One writer at a time per workspace: the cap check and the insert
        # never interleave with another store.
        # The cap is soft: a finishing image job does not take this lock.
        Workspace.objects.select_for_update().filter(pk=workspace.pk).first()
        if storage_used(workspace) + len(clean) > storage_max_bytes():
            raise MediaStorageFull("The image storage is full.")
        row = ImageReference.objects.create(
            workspace=workspace,
            created_by=actor,
            image=clean,
            content_type=info.content_type,
            width=info.width,
            height=info.height,
            size=info.size,
            sha256=hashlib.sha256(clean).hexdigest(),
            source=source,
        )
        _reference_audit(row, "media.reference_stored", actor)
    return row


def live_reference(workspace, reference_id, *, with_bytes=False):
    """The live reference `reference_id` of `workspace` (bytes deferred
    unless `with_bytes`), or None: missing, trashed, another workspace's, a
    malformed id."""
    if workspace is None:
        return None
    try:
        reference_id = uuid.UUID(str(reference_id))
    except (TypeError, ValueError):
        return None
    queryset = ImageReference.objects.filter(pk=reference_id, workspace=workspace)
    if not with_bytes:
        queryset = queryset.defer("image")
    return queryset.first()


def read_owned_image(*, actor, workspace, image_id):
    """`(bytes, ImageInfo)` of one LIVE generated image of `workspace` that
    `actor` owns in a personal workspace -- the `ImageDetailView` scoping
    (`for_actor`, the owner, personal, not trashed), re-checked by signature
    -- or None for anything else (another owner's, a trashed one, a company
    workspace's, a malformed id, bytes that no longer pass). Read-only and
    not audited: the caller audits its own copy (Phase 7b D8/D10)."""
    if getattr(actor, "pk", None) is None or workspace is None:
        return None
    if workspace.type != Workspace.Type.PERSONAL or workspace.owner_id != actor.pk:
        return None
    try:
        image_id = uuid.UUID(str(image_id))
    except (TypeError, ValueError):
        return None
    row = (
        GeneratedImage.objects.for_actor(actor, workspace=workspace)
        .filter(pk=image_id, workspace__owner=actor, workspace__type=Workspace.Type.PERSONAL)
        .first()
    )
    if row is None:
        return None
    data = bytes(row.image)
    try:
        info = image_checks.inspect(data)
    except image_checks.InvalidImage:
        return None
    return data, info


def _references_in_use(reference_id=None):
    """Ids of the references a pending `image_generate` card names or an
    unfinished job holds: retention never moves those. With
    `reference_id`, only that one is looked up (the per-row re-check)."""
    # `media` never imports `approvals`: the model comes from the string FK.
    approval_model = ImageJob._meta.get_field("approval_request").related_model
    pending = approval_model.objects.filter(
        tool_name="image_generate",
        status="pending",
        payload__arguments__has_key="reference_image",
    )
    jobs = ImageJob.objects.filter(
        reference__isnull=False,
        status__in=(ImageJob.Status.PENDING, ImageJob.Status.RUNNING),
    )
    if reference_id is not None:
        pending = pending.filter(payload__arguments__reference_image=str(reference_id))
        jobs = jobs.filter(reference_id=reference_id)
    in_use = {
        str(value)
        for value in pending.values_list("payload__arguments__reference_image", flat=True)
    }
    in_use |= {str(value) for value in jobs.values_list("reference_id", flat=True)}
    return in_use


def expire_references(now=None):
    """Retention (daily): a live reference stored more than
    `IMAGE_REFERENCE_RETENTION_DAYS` ago that no pending card names and no
    unfinished job holds (checked for the batch, then again for each row
    inside its own transaction, under the row lock) moves to the trash (audited
    `media.reference_expired`) -- also a used one whose card is decided and
    whose job finished: the job keeps `reference_sha256`. Returns how many."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=int(settings.IMAGE_REFERENCE_RETENTION_DAYS))
    ids = list(ImageReference.objects.filter(created_at__lt=cutoff).values_list("pk", flat=True))
    if not ids:
        return 0
    in_use = _references_in_use()
    moved = 0
    for reference_id in ids:
        if str(reference_id) in in_use:
            continue
        with transaction.atomic():
            row = (
                ImageReference.all_objects.select_for_update(of=("self",))
                .defer("image")
                .filter(pk=reference_id, deleted_at__isnull=True, created_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is None:
                continue
            # Re-checked under the row lock: a card or job that named this
            # reference after the batch snapshot above keeps it live.
            if _references_in_use(reference_id):
                continue
            row.deleted_at = now
            row.save(update_fields=["deleted_at", "updated_at"])
            _reference_audit(
                row,
                "media.reference_expired",
                None,
                retention_days=settings.IMAGE_REFERENCE_RETENTION_DAYS,
            )
            moved += 1
    return moved


def purge_expired_trashed_references(now=None):
    """Retention: purge references trashed more than TRASH_RETENTION_DAYS
    ago (ADR-009; audited `media.reference_purged`). A job that used one
    keeps its row (`reference` becomes NULL, `reference_sha256` stays) and
    its generated image."""
    deny_if_unattended("media_write")
    cutoff = (now or timezone.now()) - timedelta(days=settings.TRASH_RETENTION_DAYS)
    ids = list(
        ImageReference.all_objects.filter(deleted_at__lt=cutoff).values_list("pk", flat=True)
    )
    purged = 0
    for reference_id in ids:
        with transaction.atomic():
            row = (
                ImageReference.all_objects.select_for_update(of=("self",))
                .defer("image")
                .filter(pk=reference_id, deleted_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is None:
                continue
            _reference_audit(row, "media.reference_purged", None, reason="retention")
            row.delete()
            purged += 1
    return purged

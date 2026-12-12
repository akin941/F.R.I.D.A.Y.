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
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from ai_core import budgets, metering
from ai_core.models import AIBudget, ModelProvider
from audit.models import AuditLog
from audit.services import record_audit
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from media.models import GeneratedImage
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


# --- read helpers -----------------------------------------------------------


def storage_max_bytes():
    return int(settings.IMAGE_STORAGE_MAX_MB) * 1024 * 1024


def storage_used(workspace):
    """Bytes of every image of `workspace`, trashed included (until purged)."""
    total = GeneratedImage.all_objects.filter(workspace=workspace).aggregate(total=Sum("size"))
    return int(total["total"] or 0)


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


def candidates(provider_class):
    """The image rows a card of `provider_class` could be served by right
    now, in the gateway's own selection order (`local`: L1 + L3 -- only
    local, personal-data-allowed rows; `any`: every eligible row). A metered
    row without a per-image price or ceiling is left out while the `image`
    budget is active (the gateway would skip it too)."""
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

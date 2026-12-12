"""Workshop references (Phase 7b brief D8, ADR-027 decision 5): the pictures
the owner attaches on `/workshop` for a `workshop.build_from_image` call.

- `add_reference()` (the `POST references` service): the owner over the web
  in their personal workspace, never unattended; the bytes rewritten by
  `ai_core.images.sanitize_input` (PNG/JPEG only, metadata dropped, nothing
  decoded -- a refusal is `workshop_reference_invalid` with the closed
  `images.REASONS` reason, an oversized one `workshop_reference_too_large`);
  then, under a lock on the workspace row, the per-day cap
  (`WORKSHOP_REFERENCES_PER_DAY` -> `workshop_reference_daily_cap`) and the
  storage cap (live + trashed sizes plus this one within
  `WORKSHOP_REFERENCE_STORAGE_MAX_MB` -> `workshop_reference_storage_full`;
  Friday never deletes to make room) -- then one row. The client's file
  name and content type are never read.
- `trash_reference()` / `restore_reference()`: ADR-009 owner deletes are
  reversible trash moves. A picture a call is using right now is not
  trashed (`workshop_busy`); a picture whose build is in the trash is
  restored with that build, not alone.
- `add_from_media()` (Phase 7b branch 5, `POST references/from-media`): the
  same, for one of the owner's live generated images read through
  `media.services.read_owned_image` (`source=media`; re-sanitised).
- Retention (the daily `workshop.tasks.retention`): a live picture no call
  ever used (`build` null) untouched for WORKSHOP_REFERENCE_UNATTACHED_HOURS
  moves to the trash; trashed pictures are purged TRASH_RETENTION_DAYS after
  the move. A picture attached to a build follows the build's own trash,
  restore and purge (`services.trash_build` and friends).

Audit rows (`workshop.reference_added|trashed|restored|purged`) carry ids,
the source, the size, the sha256 and the provider class -- never the bytes.
"""

import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from ai_core import images
from apps.modules.workshop import services
from apps.modules.workshop.models import ProviderClass, WorkshopCall, WorkshopReference
from audit.models import AuditLog
from audit.services import record_audit
from media import services as media_services
from workspaces.models import Workspace

MiB = 1024 * 1024
# The multipart framing allowance on top of one picture (D8): a declared
# Content-Length above `max_upload_bytes() + 64 KiB` is refused unparsed.
REQUEST_SLACK_BYTES = 64 * 1024


# --- errors (brief D14: branch 3 codes) ---------------------------------------


class WorkshopReferenceInvalid(services.WorkshopError):
    """The picture is not a PNG or JPEG Friday accepts (reason: the check's)."""

    code = "workshop_reference_invalid"


class WorkshopReferenceTooLarge(services.WorkshopError):
    """The picture is larger than AI_VISION_MAX_BYTES."""

    code = "workshop_reference_too_large"
    status = 413


class WorkshopReferenceDailyCap(services.WorkshopError):
    """Today's picture uploads reached WORKSHOP_REFERENCES_PER_DAY."""

    code = "workshop_reference_daily_cap"
    status = 429


class WorkshopReferenceStorageFull(services.WorkshopError):
    """The workspace's pictures (trash included) fill their storage cap."""

    code = "workshop_reference_storage_full"
    status = 409


# --- limits ------------------------------------------------------------------------


def max_upload_bytes():
    """One picture's cap: the gateway's own input limit (AI_VISION_MAX_BYTES)."""
    return images.vision_max_bytes()


def max_request_bytes():
    return max_upload_bytes() + REQUEST_SLACK_BYTES


def storage_cap_bytes():
    return int(settings.WORKSHOP_REFERENCE_STORAGE_MAX_MB) * MiB


def storage_used(workspace):
    """Live + trashed pictures' bytes (the trash counts until it is purged)."""
    total = WorkshopReference.all_objects.filter(workspace=workspace).aggregate(total=Sum("size"))[
        "total"
    ]
    return int(total or 0)


def uploads_today(workspace, now=None):
    return WorkshopReference.all_objects.filter(
        workspace=workspace, created_at__gte=services.today_start(now)
    ).count()


def limits(workspace):
    """The `GET status` / `GET references` summary (no bytes)."""
    return {
        "max_bytes": max_upload_bytes(),
        "per_day": int(settings.WORKSHOP_REFERENCES_PER_DAY),
        "today": uploads_today(workspace),
        "storage_max_bytes": storage_cap_bytes(),
        "storage_used_bytes": storage_used(workspace),
        "unattached_hours": int(settings.WORKSHOP_REFERENCE_UNATTACHED_HOURS),
        "trash_retention_days": int(settings.TRASH_RETENTION_DAYS),
    }


def _audit(reference, action, actor, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=reference.workspace,
        resource=reference,
        metadata={
            "reference_id": str(reference.pk),
            "build_id": str(reference.build_id) if reference.build_id else None,
            **metadata,
        },
    )


def _clean(data):
    try:
        return images.sanitize_input(data)
    except images.InvalidImage as exc:
        if exc.reason == images.TOO_LARGE:
            raise WorkshopReferenceTooLarge("The picture is too large.") from exc
        raise WorkshopReferenceInvalid("The picture was refused.", reason=exc.reason) from exc


# --- upload -------------------------------------------------------------------------


def add_reference(*, actor, workspace, channel, data, provider_class=ProviderClass.LOCAL):
    """Sanitise and store one uploaded picture (see the module docstring)."""
    services.require_owner(actor=actor, workspace=workspace, channel=channel)
    if provider_class not in ProviderClass.values:
        raise services.WorkshopError("Unknown provider class.", reason="provider_class")
    clean, info = _clean(data)
    return _store(
        actor=actor,
        workspace=workspace,
        clean=clean,
        info=info,
        source=WorkshopReference.Source.UPLOAD,
        provider_class=provider_class,
    )


def add_from_media(*, actor, workspace, channel, image_id, provider_class=ProviderClass.LOCAL):
    """Phase 7b branch 5 ("Görseller'den seç", D8): copy one of the owner's
    live generated images into a new picture (`source=media`). The bytes
    come only through `media.services.read_owned_image` (the owner's live
    image in a personal workspace, re-checked) -- the pack never reads
    `media`'s tables -- and are sanitised again like an upload: a WebP
    generated image is refused `workshop_reference_invalid` (reason
    `unknown_type`). The media row is untouched. Returns None when the image
    is not one the owner may read (the view's 404)."""
    services.require_owner(actor=actor, workspace=workspace, channel=channel)
    if provider_class not in ProviderClass.values:
        raise services.WorkshopError("Unknown provider class.", reason="provider_class")
    owned = media_services.read_owned_image(actor=actor, workspace=workspace, image_id=image_id)
    if owned is None:
        return None
    data, _info = owned
    clean, info = _clean(data)
    return _store(
        actor=actor,
        workspace=workspace,
        clean=clean,
        info=info,
        source=WorkshopReference.Source.MEDIA,
        provider_class=provider_class,
        audit_extra={"media_image_id": str(image_id)},
    )


def _store(*, actor, workspace, clean, info, source, provider_class, audit_extra=None):
    with transaction.atomic():
        # One upload at a time per workspace: the two caps are read and the
        # row written under the workspace row's lock.
        Workspace.objects.select_for_update().filter(pk=workspace.pk).first()
        if uploads_today(workspace) >= int(settings.WORKSHOP_REFERENCES_PER_DAY):
            raise WorkshopReferenceDailyCap("Today's picture uploads reached their cap.")
        if storage_used(workspace) + len(clean) > storage_cap_bytes():
            raise WorkshopReferenceStorageFull("The pictures' storage cap is reached.")
        reference = WorkshopReference.objects.create(
            workspace=workspace,
            created_by=actor,
            image=clean,
            content_type=info.content_type,
            width=info.width,
            height=info.height,
            size=info.size,
            sha256=_sha256(clean),
            source=source,
            provider_class=provider_class,
        )
        _audit(
            reference,
            "workshop.reference_added",
            actor,
            source=reference.source,
            size=reference.size,
            sha256=reference.sha256,
            provider_class=reference.provider_class,
            **(audit_extra or {}),
        )
    return reference


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


# --- trash / restore (ADR-009) ---------------------------------------------------------


def _locked(reference, *, trashed):
    row = (
        WorkshopReference.all_objects.select_for_update(of=("self",))
        .defer("image")
        .filter(pk=reference.pk, workspace=reference.workspace, deleted_at__isnull=not trashed)
        .select_related("workspace", "build")
        .first()
    )
    if row is None:
        raise services.WorkshopInvalidTransition(
            "The picture is in the trash." if not trashed else "The picture is not in the trash."
        )
    return row


def in_use(reference):
    return WorkshopCall.objects.filter(
        reference=reference, status__in=WorkshopCall.IN_FLIGHT
    ).exists()


@transaction.atomic
def trash_reference(*, reference, actor, channel):
    services.require_owner(actor=actor, workspace=reference.workspace, channel=channel)
    row = _locked(reference, trashed=False)
    if in_use(row):
        raise services.WorkshopBusy("A call is using this picture.")
    row.deleted_at = timezone.now()
    row.save(update_fields=["deleted_at", "updated_at"])
    _audit(row, "workshop.reference_trashed", actor, retention_days=settings.TRASH_RETENTION_DAYS)
    return row


@transaction.atomic
def restore_reference(*, reference, actor, channel):
    """Back from the trash. Restoring moves `updated_at` on, so an
    unattached picture gets a fresh WORKSHOP_REFERENCE_UNATTACHED_HOURS."""
    services.require_owner(actor=actor, workspace=reference.workspace, channel=channel)
    row = _locked(reference, trashed=True)
    if row.build_id is not None and row.build.deleted_at is not None:
        raise services.WorkshopInvalidTransition(
            "The picture's build is in the trash; restore the build.", reason="build"
        )
    row.deleted_at = None
    row.save(update_fields=["deleted_at", "updated_at"])
    _audit(row, "workshop.reference_restored", actor)
    return row


# --- following the build (services.trash_build / restore_build / _purge) ---------------


def trash_with_build(build, *, deleted_at, actor):
    """The build's live pictures move to the trash with it, stamped with the
    build's own `deleted_at` (so the build's restore finds exactly these)."""
    rows = list(WorkshopReference.objects.filter(build=build).defer("image"))
    for row in rows:
        WorkshopReference.all_objects.filter(pk=row.pk).update(
            deleted_at=deleted_at, updated_at=timezone.now()
        )
        _audit(row, "workshop.reference_trashed", actor, reason="build")
    return len(rows)


def restore_with_build(build, *, deleted_at, actor):
    """The pictures trashed WITH the build (same stamp) come back with it; a
    picture the owner trashed on its own earlier stays in the trash."""
    if deleted_at is None:
        return 0
    rows = list(
        WorkshopReference.all_objects.filter(build=build, deleted_at=deleted_at).defer("image")
    )
    for row in rows:
        WorkshopReference.all_objects.filter(pk=row.pk).update(
            deleted_at=None, updated_at=timezone.now()
        )
        _audit(row, "workshop.reference_restored", actor, reason="build")
    return len(rows)


def purge_with_build(build):
    """Delete every picture of a build being purged (caller's transaction)."""
    rows = list(WorkshopReference.all_objects.filter(build=build).defer("image"))
    for row in rows:
        _audit(row, "workshop.reference_purged", None, reason="build")
    WorkshopReference.all_objects.filter(pk__in=[row.pk for row in rows]).delete()
    return len(rows)


# --- retention -----------------------------------------------------------------------


def expire_unattached(now=None):
    """Live pictures no call used, untouched for
    WORKSHOP_REFERENCE_UNATTACHED_HOURS, move to the trash (never deleted
    here). Returns how many."""
    now = now or timezone.now()
    cutoff = now - timedelta(hours=int(settings.WORKSHOP_REFERENCE_UNATTACHED_HOURS))
    moved = 0
    stale = WorkshopReference.objects.filter(build__isnull=True, updated_at__lt=cutoff)
    for pk in list(stale.values_list("pk", flat=True)[:1000]):
        with transaction.atomic():
            row = (
                WorkshopReference.all_objects.select_for_update(skip_locked=True, of=("self",))
                .defer("image")
                .filter(pk=pk, build__isnull=True, deleted_at__isnull=True, updated_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is None:
                continue
            WorkshopReference.all_objects.filter(pk=row.pk).update(deleted_at=now, updated_at=now)
            _audit(
                row,
                "workshop.reference_trashed",
                None,
                reason="retention",
                unattached_hours=settings.WORKSHOP_REFERENCE_UNATTACHED_HOURS,
            )
            moved += 1
    return moved


def purge_expired(now=None):
    """Pictures trashed more than TRASH_RETENTION_DAYS ago are deleted
    (`workshop.reference_purged`); a call that used one keeps its sha256.
    Returns how many."""
    cutoff = (now or timezone.now()) - timedelta(days=int(settings.TRASH_RETENTION_DAYS))
    purged = 0
    expired = WorkshopReference.all_objects.filter(deleted_at__lt=cutoff)
    for pk in list(expired.values_list("pk", flat=True)[:1000]):
        with transaction.atomic():
            row = (
                WorkshopReference.all_objects.select_for_update(skip_locked=True, of=("self",))
                .defer("image")
                .filter(pk=pk, deleted_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is None:
                continue
            _audit(row, "workshop.reference_purged", None, reason="retention")
            row.delete()
            purged += 1
    return purged

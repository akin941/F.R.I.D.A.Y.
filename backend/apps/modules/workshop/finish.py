"""The Workshop studio finish (Phase 7b brief D11, ADR-027 decision 6).

"Stüdyo fotoğrafı" on a version: the page uploads a snapshot of the stage
(rendered with the labels off -- they are an HTML overlay, so model-written
text is never in the pixels -- and composited onto the solid neutral grey
the style template names), and Friday proposes media's gated
`image_generate` card with that snapshot as its reference picture. No card,
no call: nothing is generated until the owner approves the card on
`/approvals` (ADR-023 decision 7), and the photograph is an ordinary media
image the Workshop links to.

`request_finish()`, in this order:

1. The owner over the web, in their personal workspace, never unattended
   (`services.require_owner`); the build is live and the version is one of
   its versions.
2. The fields: `style` (closed set), `note` (at most
   WORKSHOP_FINISH_NOTE_MAX_CHARS, `image_generate`'s prompt rules: no
   control or invisible characters), `size` (IMAGE_SIZES), `provider_class`
   (`local` default | `any`).
3. One finish in progress per build (`workshop_finish_pending`): a pending
   card, or an approved one whose job has not finished.
4. The provider pre-check, before anything is stored: the gateway's own
   selection probe (`has_eligible_provider(capability=image,
   reference=True, ...)`, no row written) for the class ->
   `workshop_finish_unavailable`.
5. ONE transaction: the build row locked and (3) re-checked, then
   `media.services.store_reference(source="workshop")` (sanitised,
   storage-capped), then `approvals.services.create_request(tool_name=
   "image_generate", origin=human, channel=web)` -- the same card a person
   makes on `/media`; the owner's click on the Workshop is the human
   request, the approval on `/approvals` the second click -- then the
   `WorkshopFinish` row and its audit. Any refusal (a race that removed the
   provider -> `workshop_finish_unavailable`; `storage_full`,
   `daily_limit`, any validation error -> `invalid` with the closed reason)
   rolls the reference back with it: no orphan reference, no finish row.

The prompt is Friday's template for the style plus the owner's note --
never the build's title or labels (model-written text). Audit
`workshop.finish_requested` carries the style, size, class, card id and the
reference's sha256 -- never the note or the bytes. Cost is the `image`
budget's (`media` reserves and records `ModelUsage` for `image.generate`
when the approved job runs); the Workshop's receipt lists it from the job.
"""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ai_core.models import ModelProvider
from apps.modules.workshop import services
from apps.modules.workshop.models import ProviderClass, WorkshopBuild, WorkshopFinish
from apps.modules.workshop.references import WorkshopReferenceInvalid
from audit.models import AuditLog
from audit.services import record_audit
from core.channels import CHANNEL_WEB
from media import image_generate
from media import services as media_services

IMAGE_PURPOSE = "image.generate"
TOOL_NAME = "image_generate"
REFERENCE_SOURCE = "workshop"

# Friday's style templates (D11): the background they name is the solid grey
# the page composites the snapshot onto ("nötr gri fon", `#8a8f98`).
TEMPLATES = {
    WorkshopFinish.Style.STUDIO: (
        "Ekteki 3B modelin, nötr gri fonda, yumuşak stüdyo ışığında çekilmiş gerçekçi "
        "bir ürün fotoğrafı."
    ),
    WorkshopFinish.Style.MINIATURE: (
        "Ekteki 3B modelin, nötr gri fonda, yumuşak stüdyo ışığında çekilmiş gerçekçi "
        "bir minyatür maket fotoğrafı; ince işçilik, sığ alan derinliği."
    ),
}
BACKGROUND = "#8a8f98"


# --- errors (brief D14: branch 5 codes) ---------------------------------------


class WorkshopFinishPending(services.WorkshopError):
    """A studio finish of this build is still waiting for its card or job."""

    code = "workshop_finish_pending"
    status = 409


class WorkshopFinishUnavailable(services.WorkshopError):
    """No image row that takes a reference picture serves this class."""

    code = "workshop_finish_unavailable"
    status = 409


# --- limits and the probe -------------------------------------------------------


def note_max_chars():
    return int(settings.WORKSHOP_FINISH_NOTE_MAX_CHARS)


def sizes():
    return list(getattr(settings, "IMAGE_SIZES", ()) or ())


def default_size():
    return getattr(settings, "IMAGE_DEFAULT_SIZE", "1024x1024")


def provider_available(provider_class):
    """Would the gateway find an image row that takes a reference picture
    for `provider_class`? (`local`: local, personal-data-allowed rows only.)
    A selection probe: no model call, no row."""
    from ai_core.gateway import InferenceGateway

    local = provider_class == ProviderClass.LOCAL
    return InferenceGateway().has_eligible_provider(
        purpose=IMAGE_PURPOSE,
        capability=ModelProvider.Capability.IMAGE,
        personal_data=local,
        local_only=local,
        reference=True,
    )


def availability():
    """`GET status`'s `finish` block: `{local, any}` plus the closed options."""
    return {
        "local": provider_available(ProviderClass.LOCAL),
        "any": provider_available(ProviderClass.ANY),
        "styles": list(WorkshopFinish.Style.values),
        "sizes": sizes(),
        "default_size": default_size(),
        "note_max_chars": note_max_chars(),
        "background": BACKGROUND,
    }


def prompt_for(style, note):
    """Friday's template for `style`, then the owner's note (if any)."""
    template = TEMPLATES[style]
    return f"{template} {note}" if note else template


# --- live state (read from the card and media's job, never copied) ----------------

PENDING = "pending"
APPROVED = "approved"
RUNNING = "running"
DONE = "done"
FAILED = "failed"
REJECTED = "rejected"
EXPIRED = "expired"
GONE = "gone"
# The job succeeded but its image has since been purged (the receipt keeps
# the cost; there is nothing left to show) -- not a failure.
IMAGE_GONE = "image_gone"
# Approved, yet no job appeared within `stale_after()`: the card's execution
# never started (a crash between the decision and the job). Not in
# progress, so it never blocks a new finish.
STALE = "stale"
IN_PROGRESS = frozenset({PENDING, APPROVED, RUNNING})
_UNSET = object()


def stale_after():
    """How long an approved card may wait for its job before it is stale:
    WORKSHOP_CALL_TIMEOUT_S (media creates the job in the approval's own
    transaction, so a healthy card never waits this long)."""
    return timedelta(seconds=int(settings.WORKSHOP_CALL_TIMEOUT_S))


def _card_expired(card):
    from approvals.services import approval_ttl

    return timezone.now() - card.created_at > approval_ttl(card.tool_name)


def _approved_without_job(card):
    decided = card.decided_at or card.updated_at
    if decided is not None and timezone.now() - decided > stale_after():
        return STALE
    return APPROVED


def live_state(finish, execution=_UNSET):
    """`(state, execution)`: the card's decision and, once approved, the
    job's progress from `media.image_generate.describe_execution` (or the
    `execution` a batch read already fetched -- `None` for no job)."""
    card = finish.approval_request
    if card is None:
        return GONE, None
    if card.status == "pending":
        return (EXPIRED if _card_expired(card) else PENDING), None
    if card.status == "rejected":
        return REJECTED, None
    if card.status == "expired":
        return EXPIRED, None
    if execution is _UNSET:
        execution = image_generate.describe_execution(card)
    if execution is None:
        return _approved_without_job(card), None
    job_status = execution.get("status")
    if job_status == "pending":
        return APPROVED, execution
    if job_status == "running":
        return RUNNING, execution
    if job_status == "succeeded":
        return (DONE if execution.get("image_id") else IMAGE_GONE), execution
    return FAILED, execution


def live_states(rows):
    """`[(row, state, execution)]` for many finishes: the jobs and images
    of all their cards read in two queries (no per-row lookups)."""
    rows = list(rows)
    executions = image_generate.describe_executions(
        [row.approval_request for row in rows if row.approval_request is not None]
    )
    out = []
    for row in rows:
        card = row.approval_request
        execution = executions.get(card.pk) if card is not None else None
        state, execution = live_state(row, execution)
        out.append((row, state, execution))
    return out


def _in_progress(build):
    rows = (
        WorkshopFinish.objects.filter(build=build)
        .select_related("approval_request")
        .order_by("-created_at")[:50]
    )
    return any(state in IN_PROGRESS for _, state, _ in live_states(rows))


def finish_payload(finish, execution=_UNSET):
    state, execution = live_state(finish, execution)
    card = finish.approval_request
    return {
        "id": str(finish.pk),
        "build": str(finish.build_id),
        "version": finish.version.number,
        "style": finish.style,
        "size": finish.size,
        "provider_class": finish.provider_class,
        "created_at": finish.created_at.isoformat(),
        "approval_request": str(card.pk) if card is not None else None,
        "state": state,
        "outcome": (execution or {}).get("outcome", "") if state == FAILED else "",
        "image_id": (execution or {}).get("image_id") if state == DONE else None,
        "image_trashed": bool((execution or {}).get("trashed")) if state == DONE else False,
        "cost": (execution or {}).get("cost") if execution else None,
    }


def receipt_lines(build):
    """The Workshop receipt's finish lines: each card's job cost, labelled
    as the `image` budget's (media metered and recorded it)."""
    lines = []
    total = Decimal("0")
    rows = (
        WorkshopFinish.objects.filter(build=build)
        .select_related("approval_request", "version")
        .order_by("created_at")
    )
    for row, state, execution in live_states(rows[:200]):
        cost = (execution or {}).get("cost") or "0"
        try:
            amount = Decimal(str(cost))
        except InvalidOperation:
            amount = Decimal("0")
        total += amount
        lines.append(
            {
                "finish": str(row.pk),
                "version": row.version.number,
                "style": row.style,
                "state": state,
                "cost": str(amount),
                "budget": "image",
            }
        )
    return {"finishes": lines, "finishes_total_usd": str(total)}


# --- the request ------------------------------------------------------------------


def _clean_note(note):
    note = (note or "").strip()
    if len(note) > note_max_chars():
        raise services.WorkshopError("The note is too long.", reason="note_too_long")
    if note:
        refusal = image_generate.prompt_refusal(note)
        if refusal is not None:
            raise services.WorkshopError("The note breaks the text rules.", reason=refusal)
    return note


def _refusal_code(exc):
    """The closed code behind an `approvals` refusal (`ImageRefused.code`),
    or "" for a plain validation error."""
    cause = exc.__cause__
    return str(getattr(cause, "code", "") or "")


def request_finish(
    *,
    actor,
    build,
    version_number,
    channel,
    snapshot,
    style,
    note="",
    size=None,
    provider_class=ProviderClass.LOCAL,
):
    """Store the snapshot as a media reference and propose the
    `image_generate` card with it, atomically (see the module docstring).
    Returns the `WorkshopFinish` row."""
    from approvals.services import ApprovalServiceError, create_request

    workspace = build.workspace
    services.require_owner(actor=actor, workspace=workspace, channel=channel)
    if build.deleted_at is not None:
        raise services.WorkshopInvalidTransition("The build is in the trash.")
    version = build.versions.filter(number=version_number).first()
    if version is None:
        raise services.WorkshopInvalidTransition("No such version.", reason="version")
    if style not in WorkshopFinish.Style.values:
        raise services.WorkshopError("Unknown style.", reason="style")
    size = size or default_size()
    if size not in sizes():
        raise services.WorkshopError("Unknown size.", reason="size")
    if provider_class not in ProviderClass.values:
        raise services.WorkshopError("Unknown provider class.", reason="provider_class")
    note = _clean_note(note)
    if _in_progress(build):
        raise WorkshopFinishPending("A studio finish of this build is still in progress.")
    # Before anything is stored: no reference-capable row, no reference.
    if not provider_available(provider_class):
        raise WorkshopFinishUnavailable("No image model takes a reference picture.")
    arguments = {
        "prompt": prompt_for(style, note),
        "size": size,
        "provider_class": provider_class,
    }
    with transaction.atomic():
        locked = (
            WorkshopBuild.objects.select_for_update(of=("self",))
            .filter(pk=build.pk, workspace=workspace)
            .first()
        )
        if locked is None:
            raise services.WorkshopInvalidTransition("The build is in the trash.")
        if _in_progress(locked):
            raise WorkshopFinishPending("A studio finish of this build is still in progress.")
        try:
            reference = media_services.store_reference(
                workspace=workspace, actor=actor, data=snapshot, source=REFERENCE_SOURCE
            )
        except media_services.MediaStorageFull as exc:
            raise services.WorkshopError(
                "The image storage is full.", reason=image_generate.STORAGE_FULL
            ) from exc
        except media_services.MediaReferenceInvalid as exc:
            raise WorkshopReferenceInvalid("The snapshot was refused.", reason=exc.reason) from exc
        except media_services.MediaPermissionDenied as exc:
            raise services.WorkshopPermissionDenied(str(exc), reason=exc.reason) from exc
        try:
            card = create_request(
                workspace=workspace,
                actor=actor,
                tool_name=TOOL_NAME,
                payload={"arguments": {**arguments, "reference_image": str(reference.pk)}},
                origin="human",
                channel=CHANNEL_WEB,
            )
        except ApprovalServiceError as exc:
            code = _refusal_code(exc)
            if code == image_generate.NO_PROVIDER:
                raise WorkshopFinishUnavailable(
                    "No image model takes a reference picture."
                ) from exc
            raise services.WorkshopError(
                "The image card was refused.", reason=code or "card_refused"
            ) from exc
        finish = WorkshopFinish.objects.create(
            workspace=workspace,
            build=locked,
            version=version,
            style=style,
            size=size,
            provider_class=provider_class,
            approval_request=card,
            reference=reference,
            reference_sha256=reference.sha256,
            created_by=actor,
        )
        record_audit(
            action="workshop.finish_requested",
            actor=actor,
            actor_type=AuditLog.ActorType.HUMAN,
            workspace=workspace,
            resource=finish,
            metadata={
                "finish_id": str(finish.pk),
                "build_id": str(build.pk),
                "version": version.number,
                "style": style,
                "size": size,
                "provider_class": provider_class,
                "approval_request_id": str(card.pk),
                "reference_sha256": reference.sha256,
                "note_chars": len(note),
            },
        )
    return finish


def recent(build, limit=50):
    return (
        WorkshopFinish.objects.filter(build=build)
        .select_related("approval_request", "version")
        .order_by("-created_at")[:limit]
    )

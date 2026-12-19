"""The attachment store (Phase 22 branch 1; brief D1, D2, D7, ADR-028
decisions 1 and 2). No function here calls a model.

For other apps (`assistant`, `tools.purge`, `ops`) and later branches:

- `require_access()`: the one door -- never unattended, the feature on, the
  owner over the web in their personal workspace.
- `require_type()`: may a file with this name and MIME type be uploaded?
- `add_upload()`: check, clean and store one uploaded file. A PDF's text comes
  from `attachments.pdf` (a contained child process).
- `get_live()`: the owner's live attachments by id, or `AttachmentNotFound`.
- `mark_attached()`: a message used these attachments.
- `read_image()`: a picture's bytes, checked again before they leave.
- `save_to_knowledge()`: the owner's click that copies a document's text into
  the knowledge base (ADR-028 decision 8).
- `trash_attachment()` / `restore_attachment()`: ADR-009.
- `purgeable_attachments()` / `purge_trashed_attachment()`: the gated
  `purge_trash` key `attachment_ids`.
- `expire_attachments()` / `purge_expired_trashed_attachments()`: the beats.
  They run with ATTACHMENTS_ENABLED=false too, so the store keeps emptying.

Audit rows (`attachments.added|trashed|restored|expired|purged|
saved_to_knowledge`) carry ids, kind, type, size, sha256 and counts -- never the
label, a title, the text or the bytes.
`attachments.used_in_message` is written by the caller of `mark_attached`,
which knows the message and the consent.
"""

import hashlib
import re
import unicodedata
import uuid
from datetime import timedelta
from pathlib import PurePosixPath

from django.conf import settings
from django.db import models, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from ai_core import budgets, images, metering, routing
from ai_core import vision as image_inputs
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider
from attachments import pdf
from attachments.models import Attachment
from audit.models import AuditLog
from audit.services import record_audit
from core.owner_web import require_owner_web
from core.unattended import deny_if_unattended
from knowledge.models import KnowledgeDocument
from knowledge.services import create_pasted_text_document
from workspaces.models import Workspace

MiB = 1024 * 1024
# Multipart framing on top of one file: a declared Content-Length above
# `max_upload_bytes()` plus this is refused unparsed.
REQUEST_SLACK_BYTES = 64 * 1024
LABEL_MAX_CHARS = 120
# Rows one sweep handles; the next beat takes the rest.
SWEEP_BATCH = 1000

# The purposes branch 2 calls with; here they are only probed (no call).
PURPOSE_VISION = "chat.vision"
PURPOSE_DOCUMENT = "chat.document"
# ... and the parameters of both calls (D5), which the probes need too.
TURN_PARAMS = {"max_tokens": 2048}

# `attachment_invalid` reasons of a text file; a picture's are
# `ai_core.images.REASONS`, a PDF's are in `attachments.pdf`.
NOT_UTF8 = "not_utf8"
EMPTY = "empty"
NUL = "nul"

TEXT_PLAIN = "text/plain"
TEXT_MARKDOWN = "text/markdown"
PDF = "application/pdf"
# Extension -> (kind, the MIME types that may come with it). Both come from
# the client, so both must agree. A picture's real type is then read from its
# bytes, a text file's from the extension; a PDF must parse as one.
_TYPES = {
    ".png": (Attachment.Kind.IMAGE, {images.PNG}),
    ".jpg": (Attachment.Kind.IMAGE, {images.JPEG}),
    ".jpeg": (Attachment.Kind.IMAGE, {images.JPEG}),
    ".txt": (Attachment.Kind.DOCUMENT, {TEXT_PLAIN}),
    ".md": (Attachment.Kind.DOCUMENT, {TEXT_MARKDOWN, TEXT_PLAIN}),
    ".pdf": (Attachment.Kind.DOCUMENT, {PDF}),
}
_TEXT_TYPES = {".txt": TEXT_PLAIN, ".md": TEXT_MARKDOWN}


# --- errors (brief D11) -------------------------------------------------------------


class AttachmentServiceError(Exception):
    """Base class; `code` is in `core.error_codes`, `status` the HTTP status."""

    code = "attachment_invalid"
    status = 400

    def __init__(self, message="", reason=""):
        self.reason = reason
        super().__init__(message or self.__class__.__doc__ or "")


class AttachmentsDisabled(AttachmentServiceError):
    """Attachments are turned off (ATTACHMENTS_ENABLED)."""

    code = "attachments_disabled"
    status = 404


class AttachmentPersonalOnly(AttachmentServiceError):
    """Attachments live in the personal workspace only."""

    code = "attachment_personal_only"
    status = 403


class AttachmentNotFound(AttachmentServiceError):
    """No such attachment (unknown, foreign, or not in the expected state)."""

    code = "attachment_not_found"
    status = 404


class AttachmentInvalid(AttachmentServiceError):
    """The file is not one Friday accepts (`reason`: a closed token)."""

    code = "attachment_invalid"


class AttachmentUnsupportedType(AttachmentServiceError):
    """This file type is not accepted."""

    code = "attachment_unsupported_type"
    status = 415


class AttachmentTooLarge(AttachmentServiceError):
    """The file is over its size limit."""

    code = "attachment_too_large"
    status = 413


class AttachmentDailyCap(AttachmentServiceError):
    """Today's uploads reached ATTACHMENTS_PER_DAY."""

    code = "attachment_daily_cap"
    status = 429


class AttachmentStorageFull(AttachmentServiceError):
    """The workspace's attachments (trash included) fill their storage cap."""

    code = "attachment_storage_full"
    status = 409


class AttachmentBusy(AttachmentServiceError):
    """Another PDF is being read (one at a time per install)."""

    code = "attachment_busy"
    status = 409


class AttachmentNotADocument(AttachmentServiceError):
    """Only a document's text can be saved to the knowledge base."""

    code = "attachment_not_a_document"


class AttachmentCloudConfirmRequired(AttachmentServiceError):
    """A document used in answers may reach cloud models: confirm that first."""

    code = "attachment_cloud_confirm_required"
    status = 409


# --- access and lookup --------------------------------------------------------------


def require_enabled():
    """Raise `AttachmentsDisabled` while ATTACHMENTS_ENABLED is false."""
    if not settings.ATTACHMENTS_ENABLED:
        raise AttachmentsDisabled()


def require_access(*, actor, workspace, channel):
    """Raise unless the installation owner, over the web, acts in their own
    personal workspace with the feature on. `core.owner_web.OwnerWebRequired`
    (its `code`) for another actor or channel; `UnattendedDenied` in a run."""
    deny_if_unattended("attachment_access")
    require_enabled()
    require_owner_web(actor=actor, workspace=workspace, channel=channel)
    if workspace.type != Workspace.Type.PERSONAL:
        raise AttachmentPersonalOnly()


def get_live(*, actor, workspace, ids):
    """The actor's live attachments of `workspace`, in the order of `ids`.
    One answer -- `AttachmentNotFound` -- for a malformed, repeated, unknown,
    trashed or foreign id. Never loads `data` or `text`. Call
    `require_access` first: this is a lookup, not a door."""
    try:
        wanted = [uuid.UUID(str(value)) for value in ids]
    except ValueError as exc:
        raise AttachmentNotFound() from exc
    rows = {
        row.pk: row
        for row in Attachment.objects.for_actor(actor, workspace=workspace)
        .filter(pk__in=wanted, created_by=actor)
        .select_related("workspace")
    }
    if len(rows) != len(wanted):
        raise AttachmentNotFound()
    return [rows[pk] for pk in wanted]


def read_image(attachment):
    """`(bytes, ImageInfo)` of a picture, checked again by
    `ai_core.images.inspect_input`; None for a document or for bytes that no
    longer pass."""
    if attachment.kind != Attachment.Kind.IMAGE or attachment.data is None:
        return None
    data = bytes(attachment.data)
    try:
        return data, images.inspect_input(data)
    except images.InvalidImage:
        return None


# --- limits --------------------------------------------------------------------------


class _OctetLength(models.Func):
    """The stored byte length; Postgres reads it from the column's header."""

    function = "OCTET_LENGTH"
    output_field = models.BigIntegerField()


def max_upload_bytes():
    """The largest file any accepted type may have."""
    limits = [images.vision_max_bytes(), int(settings.ATTACHMENT_TEXT_MAX_BYTES)]
    if settings.ATTACHMENT_PDF_ENABLED:
        limits.append(int(settings.ATTACHMENT_PDF_MAX_BYTES))
    return max(limits)


def max_request_bytes():
    return max_upload_bytes() + REQUEST_SLACK_BYTES


def storage_max_bytes():
    return int(settings.ATTACHMENT_STORAGE_MAX_MB) * MiB


def storage_used(workspace):
    """Bytes held by live and trashed attachments (pictures and texts)."""
    totals = Attachment.all_objects.filter(workspace=workspace).aggregate(
        data=Sum(_OctetLength("data")), text=Sum(_OctetLength("text"))
    )
    return int(totals["data"] or 0) + int(totals["text"] or 0)


def uploads_today(workspace, now=None):
    """Uploads since local midnight, trashed ones included."""
    start = timezone.localtime(now or timezone.now()).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return Attachment.all_objects.filter(workspace=workspace, created_at__gte=start).count()


def model_availability(*, personal_data=False):
    """`{"vision": {"local", "cloud"}, "chat_local", "chat_cloud"}`: is there
    a row that could answer about a picture (`vision`) or a document (`chat`)
    without the owner's consent, and one outside this machine that consent
    would open? In a conversation that is already personal (`personal_data`)
    consent opens only cloud rows allowed for personal data. Selection only:
    no model call."""
    gateway = InferenceGateway()

    def local(purpose, vision):
        return gateway.has_eligible_provider(
            purpose=purpose,
            vision=vision,
            local_only=True,
            personal_data=True,
            params=TURN_PARAMS,
        )

    def cloud(purpose, vision):
        budgeted = bool(budgets.budgets_for(purpose))

        def not_cloud(row):
            if metering.locality_of(row) != "cloud":
                return "local"
            if budgeted:
                return metering.unbudgetable_reason(
                    row, capability=ModelProvider.Capability.CHAT, params=TURN_PARAMS
                )
            return None

        return bool(
            gateway._select_providers(
                purpose=purpose,
                vision=vision,
                personal_data=personal_data,
                local_only=routing.local_only_purpose(purpose),
                skip_reason=not_cloud,
                apply_cooldown=False,
            )
        )

    return {
        "vision": {"local": local(PURPOSE_VISION, True), "cloud": cloud(PURPOSE_VISION, True)},
        "chat_local": local(PURPOSE_DOCUMENT, False),
        "chat_cloud": cloud(PURPOSE_DOCUMENT, False),
    }


def status_summary(workspace, *, personal_data=False):
    """The `GET status` body."""
    return {
        "limits": {
            "image_max_bytes": images.vision_max_bytes(),
            "text_max_bytes": int(settings.ATTACHMENT_TEXT_MAX_BYTES),
            "text_max_chars": int(settings.ATTACHMENT_TEXT_MAX_CHARS),
            "per_message": int(settings.ATTACHMENT_MAX_PER_TURN),
            "images_per_message": min(
                int(settings.ATTACHMENT_MAX_PER_TURN), image_inputs.max_images()
            ),
            "pdf_max_bytes": int(settings.ATTACHMENT_PDF_MAX_BYTES),
            "pdf_max_pages": int(settings.ATTACHMENT_PDF_MAX_PAGES),
            "per_day": int(settings.ATTACHMENTS_PER_DAY),
            "today": uploads_today(workspace),
            "unattached_hours": int(settings.ATTACHMENT_UNATTACHED_HOURS),
            "retention_days": int(settings.ATTACHMENT_RETENTION_DAYS),
            "trash_retention_days": int(settings.TRASH_RETENTION_DAYS),
        },
        "storage": {"used_bytes": storage_used(workspace), "max_bytes": storage_max_bytes()},
        "pdf_enabled": bool(settings.ATTACHMENT_PDF_ENABLED),
        **model_availability(personal_data=personal_data),
    }


# --- upload ---------------------------------------------------------------------------


def _clean_name(filename):
    """The last path part on one line, without control, format (the
    right-to-left overrides) or separator characters."""
    name = re.split(r"[/\\]", str(filename or ""))[-1]
    name = "".join(
        " " if char.isspace() else char
        for char in unicodedata.normalize("NFC", name)
        if char.isspace() or unicodedata.category(char)[0] != "C"
    )
    return " ".join(name.split())


def clean_label(filename):
    """The file name as the owner's label: cleaned, at most 120 characters."""
    return _clean_name(filename)[:LABEL_MAX_CHARS].rstrip()


def require_type(filename, declared_type):
    """`(kind, extension)` of a file that may be uploaded, from its name and
    the client's MIME type alone; `AttachmentUnsupportedType` otherwise (also
    for a PDF while ATTACHMENT_PDF_ENABLED is false)."""
    extension = PurePosixPath(_clean_name(filename)).suffix.lower()
    kind, declared_types = _TYPES.get(extension, (None, ()))
    if str(declared_type or "").lower() not in declared_types:
        raise AttachmentUnsupportedType()
    if extension == ".pdf" and not settings.ATTACHMENT_PDF_ENABLED:
        raise AttachmentUnsupportedType()
    return kind, extension


def add_upload(*, actor, workspace, channel, data, filename, declared_type):
    """Check, clean and store one uploaded file. `declared_type` is the
    client's MIME type: it can only refuse a file, never decide what it is.
    Raises an `AttachmentServiceError`; nothing is stored then."""
    require_access(actor=actor, workspace=workspace, channel=channel)
    kind, extension = require_type(filename, declared_type)
    fields = _fields_from(kind, extension, data)
    return _store(
        actor=actor, workspace=workspace, kind=kind, label=clean_label(filename), **fields
    )


def _fields_from(kind, extension, data):
    if kind == Attachment.Kind.IMAGE:
        return _image_fields(data)
    if extension == ".pdf":
        return _pdf_fields(data)
    return _document_fields(_decode_text(data), content_type=_TEXT_TYPES[extension], uploaded=data)


def _image_fields(data):
    try:
        clean, info = images.sanitize_input(data)
    except images.InvalidImage as exc:
        if exc.reason == images.TOO_LARGE:
            raise AttachmentTooLarge() from exc
        raise AttachmentInvalid(reason=exc.reason) from exc
    return {
        "data": clean,
        "content_type": info.content_type,
        "width": info.width,
        "height": info.height,
        "size": len(clean),
        "sha256": hashlib.sha256(clean).hexdigest(),
    }


def _decode_text(data):
    if len(data) > int(settings.ATTACHMENT_TEXT_MAX_BYTES):
        raise AttachmentTooLarge()
    if b"\x00" in data:
        raise AttachmentInvalid(reason=NUL)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # `from None`: the decode error object holds the file's bytes.
        raise AttachmentInvalid(reason=NOT_UTF8) from None


def _pdf_fields(data):
    if len(data) > int(settings.ATTACHMENT_PDF_MAX_BYTES):
        raise AttachmentTooLarge()
    try:
        found = pdf.extract(data)
    except pdf.PdfBusy:
        raise AttachmentBusy() from None
    except pdf.PdfRefused as exc:
        raise AttachmentInvalid(reason=exc.reason) from None
    return _document_fields(
        found.text, content_type=PDF, uploaded=data, page_count=found.page_count
    )


def _document_fields(text, *, content_type, uploaded, page_count=None):
    """A document's columns: its text cut at ATTACHMENT_TEXT_MAX_CHARS, the
    size and hash of the uploaded file (which is not kept)."""
    if not text.strip():
        raise AttachmentInvalid(reason=EMPTY)
    limit = int(settings.ATTACHMENT_TEXT_MAX_CHARS)
    stored = text[:limit]
    return {
        "text": stored,
        "content_type": content_type,
        "page_count": page_count,
        "char_count": len(stored),
        "truncated": len(text) > limit,
        "size": len(uploaded),
        "sha256": hashlib.sha256(uploaded).hexdigest(),
    }


def _store(*, actor, workspace, **fields):
    incoming = len(fields.get("data") or b"") + len(fields.get("text", "").encode())
    with transaction.atomic():
        # One upload at a time per workspace: both caps are read and the row
        # written under the workspace row's lock. Friday never deletes to
        # make room.
        Workspace.objects.select_for_update().filter(pk=workspace.pk).first()
        if uploads_today(workspace) >= int(settings.ATTACHMENTS_PER_DAY):
            raise AttachmentDailyCap()
        if storage_used(workspace) + incoming > storage_max_bytes():
            raise AttachmentStorageFull()
        row = Attachment.objects.create(workspace=workspace, created_by=actor, **fields)
        _audit(row, "attachments.added", actor)
    return row


def _audit(row, action, actor, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=row.workspace,
        resource=row,
        metadata={
            "attachment_id": str(row.pk),
            "kind": row.kind,
            "content_type": row.content_type,
            "size": row.size,
            "sha256": row.sha256,
            "page_count": row.page_count,
            "char_count": row.char_count,
            **metadata,
        },
    )


# --- use, trash, restore ---------------------------------------------------------------


@transaction.atomic
def mark_attached(attachments, *, now=None):
    """Record that a message used these live attachments (call it in the
    transaction that stores the message). The first use starts
    ATTACHMENT_RETENTION_DAYS; a later one changes nothing. Raises
    `AttachmentNotFound` if one was trashed in the meantime."""
    deny_if_unattended("attachment_write")
    ids = {row.pk for row in attachments}
    live = Attachment.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    if len(live) != len(ids):
        raise AttachmentNotFound()
    now = now or timezone.now()
    Attachment.objects.filter(pk__in=ids, attached_at__isnull=True).update(
        attached_at=now, updated_at=now
    )


@transaction.atomic
def save_to_knowledge(
    *,
    attachment,
    actor,
    channel,
    title,
    sensitivity=KnowledgeDocument.Sensitivity.PRIVATE,
    confirm_cloud=False,
):
    """Copy a live document's text into the knowledge base, as the owner asked
    (ADR-028 decision 8), and return the new `KnowledgeDocument`.

    Everything about the copy is `knowledge`'s own: role, duplicate and size
    checks (a `KnowledgeServiceError`), chunks, embedding, trash. It does not
    depend on the attachment afterwards. `private` text is stored but never
    embedded or retrieved. Anything else may reach cloud embedding and chat
    models, so it needs `confirm_cloud`. No scrubber runs (the dialog says so).
    `title` is the owner's: the label is never filled in here.

    The row stays locked until the copy is stored, so a file that is trashed
    or purged at the same moment is either copied whole or not found."""
    require_access(actor=actor, workspace=attachment.workspace, channel=channel)
    row = _locked(attachment, trashed=False)
    if row.created_by_id != actor.pk:
        raise AttachmentNotFound()
    if row.kind != Attachment.Kind.DOCUMENT:
        raise AttachmentNotADocument()
    if sensitivity != KnowledgeDocument.Sensitivity.PRIVATE and confirm_cloud is not True:
        raise AttachmentCloudConfirmRequired()
    document = create_pasted_text_document(
        workspace=row.workspace,
        actor=actor,
        title=title,
        content=row.text,
        sensitivity=sensitivity,
    )
    _audit(
        row,
        "attachments.saved_to_knowledge",
        actor,
        document_id=str(document.pk),
        sensitivity=document.sensitivity,
        cloud_allowed=document.sensitivity != KnowledgeDocument.Sensitivity.PRIVATE,
        truncated=row.truncated,
    )
    return document


def _locked(attachment, *, trashed):
    row = (
        Attachment.all_objects.select_for_update(of=("self",))
        .filter(
            pk=attachment.pk,
            workspace=attachment.workspace,
            deleted_at__isnull=not trashed,
        )
        .select_related("workspace")
        .first()
    )
    if row is None:
        raise AttachmentNotFound()
    return row


@transaction.atomic
def trash_attachment(*, attachment, actor, channel):
    """Move to the trash (reversible for TRASH_RETENTION_DAYS)."""
    require_access(actor=actor, workspace=attachment.workspace, channel=channel)
    row = _locked(attachment, trashed=False)
    row.deleted_at = timezone.now()
    row.save(update_fields=["deleted_at", "updated_at"])
    _audit(row, "attachments.trashed", actor, retention_days=settings.TRASH_RETENTION_DAYS)
    return row


@transaction.atomic
def restore_attachment(*, attachment, actor, channel):
    """Back from the trash. `updated_at` moves on, so the row gets a full
    retention window again instead of expiring at the next sweep."""
    require_access(actor=actor, workspace=attachment.workspace, channel=channel)
    row = _locked(attachment, trashed=True)
    row.deleted_at = None
    row.save(update_fields=["deleted_at", "updated_at"])
    _audit(row, "attachments.restored", actor)
    return row


# --- retention and purge ------------------------------------------------------------------


def _windows():
    return (
        timedelta(hours=int(settings.ATTACHMENT_UNATTACHED_HOURS)),
        timedelta(days=int(settings.ATTACHMENT_RETENTION_DAYS)),
    )


def expires_at(attachment):
    """When a live attachment moves to the trash; None for a trashed one."""
    if attachment.deleted_at is not None:
        return None
    unattached, used = _windows()
    if attachment.attached_at is None:
        return attachment.updated_at + unattached
    return max(attachment.attached_at, attachment.updated_at) + used


def purge_at(attachment):
    """When a trashed attachment is deleted; None for a live one."""
    if attachment.deleted_at is None:
        return None
    return attachment.deleted_at + timedelta(days=int(settings.TRASH_RETENTION_DAYS))


def expire_attachments(now=None):
    """Move to the trash what no message used for ATTACHMENT_UNATTACHED_HOURS
    and what a message first used more than ATTACHMENT_RETENTION_DAYS ago
    (both counted again from a restore). Never deletes. Returns how many."""
    now = now or timezone.now()
    unattached, used = _windows()
    due = Q(attached_at__isnull=True, updated_at__lt=now - unattached) | Q(
        attached_at__lt=now - used, updated_at__lt=now - used
    )
    moved = 0
    for pk in list(Attachment.objects.filter(due).values_list("pk", flat=True)[:SWEEP_BATCH]):
        with transaction.atomic():
            row = (
                Attachment.objects.select_for_update(skip_locked=True, of=("self",))
                .filter(due, pk=pk)
                .select_related("workspace")
                .first()
            )
            if row is None:
                continue
            row.deleted_at = now
            row.save(update_fields=["deleted_at", "updated_at"])
            if row.attached_at is None:
                window = {
                    "reason": "unattached",
                    "unattached_hours": settings.ATTACHMENT_UNATTACHED_HOURS,
                }
            else:
                window = {
                    "reason": "retention",
                    "retention_days": settings.ATTACHMENT_RETENTION_DAYS,
                }
            _audit(row, "attachments.expired", None, **window)
            moved += 1
    return moved


def purgeable_attachments(workspace):
    """Trashed attachments of `workspace` (the `purge_trash` key)."""
    return Attachment.all_objects.filter(workspace=workspace, deleted_at__isnull=False)


def purge_trashed_attachment(attachment, *, reason, actor=None, approval_request_id=None):
    """Delete one trashed attachment for good (ADR-009): only from the sweep
    (`reason="retention"`) or an approved `purge_trash` request
    (`reason="approval"`). The caller holds the transaction and the row lock.
    A row that is no longer trashed is left alone."""
    deny_if_unattended("attachment_write")
    if attachment.deleted_at is None:
        return False
    _audit(
        attachment,
        "attachments.purged",
        actor,
        reason=reason,
        approval_request_id=approval_request_id or "",
    )
    attachment.delete()
    return True


def purge_expired_trashed_attachments(now=None):
    """Delete what was trashed more than TRASH_RETENTION_DAYS ago. Returns
    how many."""
    cutoff = (now or timezone.now()) - timedelta(days=int(settings.TRASH_RETENTION_DAYS))
    expired = Attachment.all_objects.filter(deleted_at__lt=cutoff)
    purged = 0
    for pk in list(expired.values_list("pk", flat=True)[:SWEEP_BATCH]):
        with transaction.atomic():
            row = (
                Attachment.all_objects.select_for_update(skip_locked=True, of=("self",))
                .filter(pk=pk, deleted_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is not None and purge_trashed_attachment(row, reason="retention"):
                purged += 1
    return purged

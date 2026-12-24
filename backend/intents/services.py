"""The standing-intent lifecycle (Phase 18 D6, ADR-022 decision 5).

Owner services (`create_intent`, `update_intent`, `cancel_intent`,
`restore_intent`) are confirm-class under ADR-008/009 -- in-app,
reversible, with no effect -- so they need no `ApprovalRequest`; each one
refuses inside an unattended context and checks the installation owner over
the web channel in their own personal workspace (`core.owner_web`).

`create_intent` is the one door for every path (the `/journey` form, a chat
draft card): the kind must be one this app subscribes to, the condition
must be in the kind's closed set, and a subject must pass the owning app's
`validate` callback through `core.events.validate_subject` (an id of
another workspace, a deleted row, any forged value -> `subject_invalid`).

System sweeps (`expire_intents`, `purge_expired_trashed_intents`) and the
gate-class purge (`purge_trashed_intent`, called only by the approved
`purge_trash` request) write through `queryset.update()` / `delete()`
outside any unattended context.

Audit metadata carries ids, kinds, conditions and counts only -- never the
label or the subject label.
"""

from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.models import AuditLog
from audit.services import record_audit
from core import events, probes
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from intents.models import StandingIntent
from workspaces.models import Workspace

# The v1 kinds (D5). The handler subscribes to exactly these; an intent can
# name no other kind.
SUPPORTED_KINDS = (
    "approvals.decided",
    "flows.run_finished",
    "harness.implementation_finished",
    "nodes.came_online",
    "tasks.completed",
)

# Friday-authored wording for the default label (never a subject label: a
# subject label may be client-supplied text, e.g. a node name set at
# pairing, and the label reaches a notice title and the digest).
KIND_PHRASES = {
    "approvals.decided": "Onay kararı verilince",
    "flows.run_finished": "Akış çalışması bitince",
    "harness.implementation_finished": "Uygulama işi bitince",
    "nodes.came_online": "Cihaz çevrimiçi olunca",
    "tasks.completed": "Görev tamamlanınca",
}
CONDITION_PHRASES = {
    "succeeded": "başarılı",
    "failed": "başarısız",
    "cancelled": "iptal",
    "approved": "onaylandı",
    "rejected": "reddedildi",
    "expired": "süresi doldu",
}
GENERIC_PHRASE = "Olay gerçekleşince"


class IntentServiceError(Exception):
    code = "intent.invalid"

    def __init__(self, message="", reason=""):
        self.reason = reason
        super().__init__(message or self.__class__.__doc__ or "")


class IntentInvalid(IntentServiceError):
    """The intent is outside its closed rules (kind, condition, label, TTL)."""

    code = "intent.invalid"


class IntentPermissionDenied(IntentServiceError):
    """Only the owner, over the web, in their personal workspace."""

    code = "intent.permission_denied"


class IntentSubjectInvalid(IntentServiceError):
    """The subject is not a current id of this kind in this workspace."""

    code = "intent.subject_invalid"


class IntentLimit(IntentServiceError):
    """Too many active intents in this workspace."""

    code = "intent.limit"


class IntentInvalidTransition(IntentServiceError):
    """The intent is not in a state that allows this."""

    code = "intent.invalid_transition"


class IntentDraftAlreadyConfirmed(IntentServiceError):
    """This chat draft was already confirmed."""

    code = "intent.draft_already_confirmed"


# --- helpers -------------------------------------------------------------


def _require_owner(*, actor, workspace, channel):
    deny_if_unattended("intent_write")
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise IntentPermissionDenied(str(exc), reason=exc.code) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise IntentPermissionDenied(
            "Standing intents live in the personal workspace only.", reason="personal_only"
        )


def default_label(event_kind, condition=""):
    """The Friday-authored label of an intent with no owner-typed one."""
    phrase = KIND_PHRASES.get(event_kind, GENERIC_PHRASE)
    _, _, value = (condition or "").partition("=")
    if value:
        phrase = f"{phrase} ({CONDITION_PHRASES.get(value, value)})"
    return phrase


def condition_phrase(condition):
    """The Turkish phrase of a closed condition (`status=failed` ->
    "başarısız"); "" for no condition."""
    _, _, value = (condition or "").partition("=")
    return CONDITION_PHRASES.get(value, value) if value else ""


def clean_label(label, event_kind, condition=""):
    cleaned = " ".join(str(label or "").split())
    if not cleaned:
        cleaned = default_label(event_kind, condition)
    try:
        probes.validate_label(cleaned)
    except probes.ProbeResultInvalid as exc:
        raise IntentInvalid("The label is not plain short text.", reason="label_invalid") from exc
    return cleaned


def ttl_hours_or_default(ttl_hours):
    if ttl_hours in (None, ""):
        return int(settings.INTENTS_DEFAULT_TTL_HOURS)
    if isinstance(ttl_hours, bool):
        raise IntentInvalid("The TTL must be a whole number of hours.", reason="ttl_invalid")
    try:
        value = int(ttl_hours)
    except (TypeError, ValueError) as exc:
        raise IntentInvalid(
            "The TTL must be a whole number of hours.", reason="ttl_invalid"
        ) from exc
    if value != ttl_hours and str(value) != str(ttl_hours):
        raise IntentInvalid("The TTL must be a whole number of hours.", reason="ttl_invalid")
    if not 1 <= value <= int(settings.INTENTS_MAX_TTL_HOURS):
        raise IntentInvalid(
            f"The TTL must be between 1 and {settings.INTENTS_MAX_TTL_HOURS} hours.",
            reason="ttl_invalid",
        )
    return value


def check_kind(event_kind, condition=""):
    if event_kind not in SUPPORTED_KINDS or events.get_kind(event_kind) is None:
        raise IntentInvalid("Unknown event kind.", reason="kind_invalid")
    if not events.is_condition_allowed(event_kind, condition or ""):
        raise IntentInvalid("Unknown condition for this kind.", reason="condition_invalid")


def subject_label_for(event_kind, workspace, actor, subject):
    """The owning app's current label for `subject` ("" when it is not in
    the candidate list any more). Display only."""
    if not subject:
        return ""
    for candidate, label in events.list_subjects(event_kind, workspace, actor):
        if candidate == subject:
            return label
    return ""


def active_count(workspace, now=None):
    now = now or timezone.now()
    return StandingIntent.objects.filter(
        workspace=workspace, status=StandingIntent.Status.ACTIVE, expires_at__gt=now
    ).count()


def _lock_workspace(workspace):
    """Serialise the active cap per workspace."""
    Workspace.objects.select_for_update().filter(pk=workspace.pk).first()


def _record(intent, action, actor, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=intent.workspace,
        resource=intent,
        metadata={
            "status": intent.status,
            "event_kind": intent.event_kind,
            "has_subject": bool(intent.subject),
            "condition": intent.condition,
            **metadata,
        },
    )


# --- owner services ------------------------------------------------------


def create_intent(
    *,
    workspace,
    actor,
    channel,
    event_kind,
    subject="",
    condition="",
    label="",
    ttl_hours=None,
    origin=StandingIntent.Origin.FORM,
    draft_ref=None,
):
    """Create one active standing intent (confirm-class, no effect)."""
    _require_owner(actor=actor, workspace=workspace, channel=channel)
    condition = condition or ""
    subject = subject or ""
    check_kind(event_kind, condition)
    if subject and not events.validate_subject(event_kind, workspace, actor, subject):
        raise IntentSubjectInvalid("The subject is not valid here.", reason="subject_invalid")
    cleaned = clean_label(label, event_kind, condition)
    hours = ttl_hours_or_default(ttl_hours)
    now = timezone.now()
    with transaction.atomic():
        _lock_workspace(workspace)
        if (
            draft_ref is not None
            and StandingIntent.all_objects.filter(draft_ref=draft_ref).exists()
        ):
            raise IntentDraftAlreadyConfirmed("This draft was already confirmed.")
        if active_count(workspace, now) >= int(settings.INTENTS_MAX_ACTIVE):
            raise IntentLimit(
                f"At most {settings.INTENTS_MAX_ACTIVE} active intents per workspace."
            )
        try:
            with transaction.atomic():
                intent = StandingIntent.objects.create(
                    workspace=workspace,
                    created_by=actor,
                    label=cleaned,
                    event_kind=event_kind,
                    subject=subject,
                    subject_label=subject_label_for(event_kind, workspace, actor, subject),
                    condition=condition,
                    origin=origin,
                    draft_ref=draft_ref,
                    expires_at=now + timedelta(hours=hours),
                )
        except IntegrityError as exc:
            raise IntentDraftAlreadyConfirmed("This draft was already confirmed.") from exc
        _record(intent, "intent.created", actor, origin=origin, ttl_hours=hours)
    return intent


def _locked(intent, actor, *, trashed):
    row = (
        StandingIntent.all_objects.select_for_update(of=("self",))
        .filter(pk=intent.pk, workspace=intent.workspace, deleted_at__isnull=not trashed)
        .select_related("workspace")
        .first()
    )
    if row is None:
        raise IntentInvalidTransition(
            "The intent is in the trash." if not trashed else "The intent is not in the trash."
        )
    return row


@transaction.atomic
def update_intent(*, intent, actor, channel, label=None, ttl_hours=None):
    """Edit an active intent's label and/or TTL (counted from now)."""
    _require_owner(actor=actor, workspace=intent.workspace, channel=channel)
    row = _locked(intent, actor, trashed=False)
    if row.status != StandingIntent.Status.ACTIVE:
        raise IntentInvalidTransition("Only an active intent can be edited.")
    changed = []
    if label is not None:
        row.label = clean_label(label, row.event_kind, row.condition)
        changed.append("label")
    if ttl_hours is not None:
        row.expires_at = timezone.now() + timedelta(hours=ttl_hours_or_default(ttl_hours))
        changed.append("expires_at")
    if changed:
        row.save(update_fields=[*changed, "updated_at"])
        _record(row, "intent.updated", actor, fields=changed)
    return row


@transaction.atomic
def cancel_intent(*, intent, actor, channel):
    """Cancel = move to the trash (ADR-009, reversible for
    TRASH_RETENTION_DAYS). An active intent becomes `cancelled`; a fired or
    expired one keeps its status (forget from the timeline)."""
    _require_owner(actor=actor, workspace=intent.workspace, channel=channel)
    row = _locked(intent, actor, trashed=False)
    if row.status == StandingIntent.Status.ACTIVE:
        row.status = StandingIntent.Status.CANCELLED
    row.deleted_at = timezone.now()
    row.save(update_fields=["status", "deleted_at", "updated_at"])
    _record(row, "intent.trashed", actor, retention_days=settings.TRASH_RETENTION_DAYS)
    return row


@transaction.atomic
def restore_intent(*, intent, actor, channel):
    """Bring a trashed intent back. A cancelled one is active again while
    its TTL lasts (and the active cap allows), else `expired`."""
    _require_owner(actor=actor, workspace=intent.workspace, channel=channel)
    _lock_workspace(intent.workspace)
    row = _locked(intent, actor, trashed=True)
    now = timezone.now()
    if row.status == StandingIntent.Status.CANCELLED:
        if row.expires_at <= now:
            row.status = StandingIntent.Status.EXPIRED
        elif active_count(row.workspace, now) >= int(settings.INTENTS_MAX_ACTIVE):
            raise IntentLimit(
                f"At most {settings.INTENTS_MAX_ACTIVE} active intents per workspace."
            )
        else:
            row.status = StandingIntent.Status.ACTIVE
    row.deleted_at = None
    row.save(update_fields=["status", "deleted_at", "updated_at"])
    _record(row, "intent.restored", actor)
    return row


# --- system sweeps and the gate-class purge -------------------------------


def expire_intents(now=None):
    """Hourly: active intents past `expires_at` become `expired` (no
    notice). Returns how many."""
    now = now or timezone.now()
    return StandingIntent.all_objects.filter(
        status=StandingIntent.Status.ACTIVE, expires_at__lte=now
    ).update(status=StandingIntent.Status.EXPIRED, updated_at=now)


def purgeable_intents(workspace):
    """Trashed intents of `workspace` (the `purge_trash` `intent_ids` key)."""
    return StandingIntent.all_objects.filter(workspace=workspace, deleted_at__isnull=False)


def purge_trashed_intent(intent, *, reason, actor=None, approval_request_id=None):
    """Permanently delete one trashed intent (ADR-009): only from the
    retention sweep (`reason="retention"`) or an approved `purge_trash`
    request (`reason="approval"`). Caller holds the transaction. A row that
    is no longer trashed (restored meanwhile) is left alone."""
    deny_if_unattended("intent_write")
    if intent.deleted_at is None:
        return False
    record_audit(
        action="intent.purged",
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=intent.workspace,
        resource=intent,
        metadata={"reason": reason, "approval_request_id": approval_request_id or ""},
    )
    intent.delete()
    return True


def purge_expired_trashed_intents(now=None):
    """Retention: purge intents trashed more than TRASH_RETENTION_DAYS ago."""
    cutoff = (now or timezone.now()) - timedelta(days=settings.TRASH_RETENTION_DAYS)
    purged = 0
    ids = list(
        StandingIntent.all_objects.filter(deleted_at__lt=cutoff).values_list("pk", flat=True)
    )
    for intent_id in ids:
        with transaction.atomic():
            row = (
                StandingIntent.all_objects.select_for_update(of=("self",))
                .filter(pk=intent_id, deleted_at__lt=cutoff)
                .select_related("workspace")
                .first()
            )
            if row is not None and purge_trashed_intent(row, reason="retention"):
                purged += 1
    return purged

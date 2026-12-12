"""Workshop voice drafts (Phase 7b brief D4, ADR-027 decision 2).

A draft is what a voice turn asked the Workshop for -- a proposal the owner
opens on `/workshop`, never a call. This module holds the draft rules the
route (`voice_route.py`), the drafts API (`views_drafts.py`), `POST calls`
(`builder.request_call`) and the minute sweep (`tasks.sweep_calls`) share:

- live = not expired (`expires_at`, created + WORKSHOP_DRAFT_TTL_HOURS),
  not used, not dismissed; at most WORKSHOP_MAX_LIVE_DRAFTS live per
  workspace (checked by the route's handler and again in its commit);
- `create_draft` runs only in the route's guarded `commit()`;
- `claim_for_call` marks a live draft used, once, inside `POST calls`'s
  transaction (a compare-and-set: two tabs cannot both use it);
- `sweep_drafts` hard-deletes a draft one day after it stopped being live
  (expired, used or dismissed): retention of Friday's own short-lived
  proposals, not an ADR-009 owner delete; the words also stay in the
  conversation message.

No network, no model call, no task here. Audit rows carry the source and
the text's length -- never the text (D17).
"""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.modules.workshop.models import WorkshopDraft
from audit.models import AuditLog
from audit.services import record_audit

SWEEP_AFTER = timedelta(days=1)


class TooManyDrafts(Exception):  # noqa: N818 -- the rule's name
    """WORKSHOP_MAX_LIVE_DRAFTS drafts are already live in the workspace."""


def ttl():
    return timedelta(hours=int(settings.WORKSHOP_DRAFT_TTL_HOURS))


def live(queryset=None, *, now=None):
    """The live drafts of `queryset` (default: every draft)."""
    now = now or timezone.now()
    rows = WorkshopDraft.objects.all() if queryset is None else queryset
    return rows.filter(expires_at__gt=now, used_at__isnull=True, dismissed_at__isnull=True)


def live_count(workspace, *, now=None):
    return live(WorkshopDraft.objects.filter(workspace=workspace), now=now).count()


def at_cap(workspace, *, now=None):
    return live_count(workspace, now=now) >= int(settings.WORKSHOP_MAX_LIVE_DRAFTS)


def _audit(draft, action, actor, **metadata):
    record_audit(
        action=action,
        actor=actor,
        actor_type=AuditLog.ActorType.HUMAN if actor else AuditLog.ActorType.SYSTEM,
        workspace=draft.workspace,
        resource=draft,
        metadata={"draft_id": str(draft.pk), **metadata},
    )


def create_draft(*, draft_id, workspace, actor, text, source, now=None):
    """The route's commit: one draft row with the handler's id. Refuses
    (`TooManyDrafts`) at the live cap, re-checked here under a lock on the
    workspace's drafts so a burst of turns cannot pass it together."""
    now = now or timezone.now()
    with transaction.atomic():
        # Serialise concurrent commits for the workspace's drafts.
        list(
            WorkshopDraft.objects.select_for_update()
            .filter(workspace=workspace, expires_at__gt=now)
            .values_list("pk", flat=True)
        )
        if at_cap(workspace, now=now):
            raise TooManyDrafts()
        draft = WorkshopDraft.objects.create(
            id=draft_id,
            workspace=workspace,
            created_by=actor,
            text=text,
            source=source,
            expires_at=now + ttl(),
        )
        _audit(draft, "workshop.draft_created", actor, source=source, length=len(text))
    return draft


def mark_opened(draft, *, now=None):
    """`GET drafts/<id>`: the first open is recorded (later opens keep it)."""
    if draft.opened_at is None:
        draft.opened_at = now or timezone.now()
        draft.save(update_fields=["opened_at", "updated_at"])
    return draft


def dismiss(draft, *, actor, now=None):
    """`POST drafts/<id>/dismiss`: hides the draft (it stops being live and
    the sweep deletes it a day later). Dismissing twice changes nothing."""
    if draft.dismissed_at is None:
        draft.dismissed_at = now or timezone.now()
        draft.save(update_fields=["dismissed_at", "updated_at"])
        _audit(draft, "workshop.draft_dismissed", actor)
    return draft


def claim_for_call(*, workspace, draft_id, now=None):
    """Mark the workspace's live draft `draft_id` used, once. True when this
    call claimed it; False when it is missing, foreign, expired, dismissed
    or already used (the caller refuses `invalid`)."""
    now = now or timezone.now()
    rows = live(WorkshopDraft.objects.filter(workspace=workspace, pk=draft_id), now=now)
    return rows.update(used_at=now, updated_at=now) == 1


def sweep_drafts(now=None):
    """Hard-delete drafts that stopped being live at least a day ago.
    Returns the number deleted."""
    now = now or timezone.now()
    cutoff = now - SWEEP_AFTER
    stale = Q(expires_at__lte=cutoff) | Q(used_at__lte=cutoff) | Q(dismissed_at__lte=cutoff)
    deleted, _ = WorkshopDraft.objects.filter(stale).delete()
    return deleted

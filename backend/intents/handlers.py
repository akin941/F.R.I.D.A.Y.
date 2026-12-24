"""The `core.events` subscriber of standing intents (Phase 18 D6).

One global handler for every supported kind. It does exactly one thing:
one indexed `queryset.update()` that marks the matching intents `fired`.
No message, no tool, no card, no model call, no Celery task -- the owner
hears about it only through the `intents.fired` probe and the
owner-enabled heartbeat.

What matches: same workspace (the event's), same kind, `active`, not
trashed, not expired, subject "" (any) or the event's subject, condition
"" (any) or one of the event's `attr=value` pairs.

Flood guard: one-shot (`status=active` is part of the filter, so a second
matching event -- a reconnect storm of `nodes.came_online` -- updates
nothing), plus a per-workspace cap: when `INTENTS_MAX_FIRED_PER_DAY`
intents of the workspace already fired in the last 24 h, the same
statement updates nothing (a correlated count in the UPDATE's WHERE, so it
stays one statement). A dropped fire is logged (workspace id, kind and a
count only -- never a label or a subject): when the statement fired
nothing, one more indexed `count()` of the same match tells a cap drop
from "nothing matched" (the correlated count is evaluated against the
statement's snapshot, so a drop is all-or-nothing). The firing path itself
stays one statement. The warning is throttled to one per workspace, kind
and UTC day (a cache `add`, fail-open), so a reconnect storm past the cap
logs once.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, IntegerField, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from intents.models import StandingIntent

logger = logging.getLogger(__name__)
_DROP_LOG_TTL_SECONDS = 24 * 60 * 60


def _conditions(event):
    return ["", *(f"{attr}={value}" for attr, value in event.attrs.items())]


def fire_matching(event, *, now=None) -> int:
    """Mark every matching active intent `fired`. Returns how many."""
    now = now or timezone.now()
    cap = int(settings.INTENTS_MAX_FIRED_PER_DAY)
    fired_recently = (
        StandingIntent.all_objects.filter(
            workspace_id=event.workspace_id, fired_at__gte=now - timedelta(hours=24)
        )
        .values("workspace_id")
        .annotate(n=Count("id"))
        .values("n")[:1]
    )
    matching = StandingIntent.objects.filter(
        workspace_id=event.workspace_id,
        event_kind=event.kind,
        status=StandingIntent.Status.ACTIVE,
        expires_at__gt=now,
        condition__in=_conditions(event),
    ).filter(Q(subject="") | Q(subject=event.subject))
    fired = (
        matching.alias(
            fired_recently=Coalesce(Subquery(fired_recently, output_field=IntegerField()), Value(0))
        )
        .filter(fired_recently__lt=cap)
        .update(
            status=StandingIntent.Status.FIRED,
            fired_at=now,
            fired_event_id=event.id[:64],
            updated_at=now,
        )
    )
    if fired == 0:
        dropped = matching.count()
        if dropped and _first_drop_today(event, now):
            logger.warning(
                "intents.fire_dropped_by_daily_cap workspace=%s kind=%s dropped=%d cap=%d",
                event.workspace_id,
                event.kind,
                dropped,
                cap,
            )
    return fired


def _first_drop_today(event, now) -> bool:
    """Throttle: one cap-drop warning per (workspace, kind, UTC day). A cache
    failure fails open (the warning is logged)."""
    key = f"intents:cap_drop:{event.workspace_id}:{event.kind}:{now.date().isoformat()}"
    try:
        return bool(cache.add(key, 1, timeout=_DROP_LOG_TTL_SECONDS))
    except Exception:  # noqa: BLE001 -- any cache backend error: log anyway
        return True


def on_event(event) -> None:
    """The `core.events` handler (dispatched after commit, isolated)."""
    fire_matching(event)


def subscribe_all():
    from core import events
    from intents.services import SUPPORTED_KINDS

    for kind in SUPPORTED_KINDS:
        events.subscribe(kind, on_event)

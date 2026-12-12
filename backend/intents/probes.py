"""The `intents.fired` probe (Phase 18 D6): standing intents that fired in
the last 24 h, keyed by intent id, labelled "Haber: <label>" (the
owner-confirmed label; never the subject label), linking to
`/journey/<id>`. The owner-enabled heartbeat turns each new key into one
notice (`proactive.runs._notify_delta`); there is no other notice writer.
With the heartbeat off the intent still shows `fired` on `/journey`.
Deterministic, read-only, decides nothing."""

from datetime import timedelta

from django.conf import settings

from core import probes
from intents.models import StandingIntent

PROBE_NAME = "intents.fired"
FIRED_WINDOW = timedelta(hours=24)


def collect(workspace, owner, now) -> probes.ProbeResult:
    fired = (
        StandingIntent.objects.for_actor(owner, workspace=workspace)
        .filter(status=StandingIntent.Status.FIRED, fired_at__gte=now - FIRED_WINDOW)
        .order_by("-fired_at", "-id")
    )
    max_keys = int(settings.PROACTIVE_PROBE_MAX_KEYS)
    rows = list(fired.values_list("id", "label")[:max_keys])
    items = tuple(
        probes.ProbeItem(
            key=str(pk),
            label=probes.safe_label(label, "haber isteği", prefix="Haber: "),
            link=f"/journey/{pk}",
        )
        for pk, label in rows[: probes.MAX_ITEMS]
    )
    return probes.ProbeResult(
        count=fired.count(),
        data_class=probes.data_class_of(workspace),
        items=items,
        item_keys=tuple(str(pk) for pk, _ in rows),
    )


SPEC = probes.ProbeSpec(
    name=PROBE_NAME,
    owner_app="intents",
    collect=collect,
    digest_section="intents",
    notice_kind=PROBE_NAME,
    link="/journey",
    notice_template="{label}",
)


def register():
    probes.register_probe(SPEC)

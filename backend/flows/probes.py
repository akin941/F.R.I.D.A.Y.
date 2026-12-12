"""The `flows.notified` probe (Phase 20 D4, ADR-024 decision 4): the notices
bridge. Unattended runs finished in the last 24 h that left `notify`
messages, keyed by run id, labelled "Akış: <flow name>" (the owner's flow
name through `probes.safe_label`), linking `/flows/runs/<id>`. **A notice
never carries a notify text**: it may be rendered from untrusted data (a
feed title, a webhook body), so the owner opens the run to read it. The
owner-enabled heartbeat turns each new key into one notice
(`proactive.runs._notify_delta`); there is no other notice writer. Manual
runs are excluded (the owner is on the run page). Deterministic,
read-only, decides nothing."""

from datetime import timedelta

from django.conf import settings

from core import probes
from flows.models import FlowRun

PROBE_NAME = "flows.notified"
NOTIFIED_WINDOW = timedelta(hours=24)
LABEL_PREFIX = "Akış: "
LABEL_FALLBACK = "akış"


def collect(workspace, owner, now) -> probes.ProbeResult:
    runs = (
        FlowRun.objects.for_actor(owner, workspace=workspace)
        .exclude(trigger_kind__in=FlowRun.ATTENDED_TRIGGERS)
        .exclude(messages=[])
        .filter(
            status__in=list(FlowRun.TERMINAL),
            finished_at__gte=now - NOTIFIED_WINDOW,
            flow__deleted_at__isnull=True,
        )
        .order_by("-finished_at", "-id")
    )
    max_keys = int(settings.PROACTIVE_PROBE_MAX_KEYS)
    # Only the id and the owner's flow name are read -- never `messages`.
    rows = list(runs.values_list("id", "flow__name")[:max_keys])
    items = tuple(
        probes.ProbeItem(
            key=str(pk),
            label=probes.safe_label(name, LABEL_FALLBACK, prefix=LABEL_PREFIX),
            link=f"/flows/runs/{pk}",
        )
        for pk, name in rows[: probes.MAX_ITEMS]
    )
    return probes.ProbeResult(
        count=runs.count(),
        data_class=probes.data_class_of(workspace),
        items=items,
        item_keys=tuple(str(pk) for pk, _ in rows),
    )


SPEC = probes.ProbeSpec(
    name=PROBE_NAME,
    owner_app="flows",
    collect=collect,
    digest_section="flows",
    notice_kind=PROBE_NAME,
    link="/flows",
    notice_template="{label}",
)


def register():
    probes.register_probe(SPEC)

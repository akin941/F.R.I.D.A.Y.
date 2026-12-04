"""Read-only summaries other kernel apps may show (the HUD, Phase 14).

Counts, closed codes and times only -- never a flow name, definition,
input, output or message."""

from datetime import timedelta

from django.db.models import Min
from django.utils import timezone

from flows.models import Flow, FlowRun

RECENT_HOURS = 24


def hud_summary(actor, workspace) -> dict:
    """The stream workspace's flows, through `for_actor()`: how many are on,
    the earliest next scheduled start, live and waiting runs, the last day's
    failures and the latest finished run's status and closed code."""
    flows = Flow.objects.for_actor(actor, workspace=workspace)
    # Runs of trashed flows do not count (they were cancelled with it).
    runs = FlowRun.objects.for_actor(actor, workspace=workspace).filter(
        flow__deleted_at__isnull=True
    )
    enabled = flows.filter(enabled=True)
    since = timezone.now() - timedelta(hours=RECENT_HOURS)
    last = (
        runs.filter(status__in=list(FlowRun.TERMINAL), finished_at__isnull=False)
        .order_by("-finished_at")
        .values("status", "error_code", "finished_at")
        .first()
    )
    next_run = enabled.aggregate(at=Min("next_run_at"))["at"]
    return {
        "enabled": enabled.count(),
        "next_run_at": next_run.isoformat() if next_run else None,
        "running": runs.filter(status__in=[FlowRun.Status.QUEUED, FlowRun.Status.RUNNING]).count(),
        "waiting": runs.filter(status=FlowRun.Status.WAITING).count(),
        "failed_recent": runs.filter(status=FlowRun.Status.FAILED, finished_at__gte=since).count(),
        "last_run": (
            {
                "status": last["status"],
                "error_code": last["error_code"],
                "finished_at": last["finished_at"].isoformat(),
            }
            if last
            else None
        ),
    }

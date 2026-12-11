from celery import shared_task
from django.conf import settings

from flows import engine, services, triggers
from flows.models import FlowRun


@shared_task(
    name="flows.tasks.execute_run",
    # The engine checks FLOWS_RUN_TIMEOUT_S between steps; this hard limit
    # ends a step that never returns.
    time_limit=settings.FLOWS_RUN_TIMEOUT_S + 60,
)
def execute_run(run_id: str) -> None:
    """Execute one flow run (payload: the run id only). A missing or
    already-claimed run is a no-op."""
    run = (
        FlowRun.objects.select_related("version", "workspace", "requested_by")
        .filter(pk=run_id)
        .first()
    )
    if run is None:
        return
    finished = engine.execute(run)
    if finished.status in FlowRun.TERMINAL and finished.started_at is not None:
        services.record_finished(finished)


@shared_task(name="flows.tasks.resume_run", time_limit=settings.FLOWS_RUN_TIMEOUT_S + 60)
def resume_run(request_id: str, decision: str) -> None:
    """Resume the run waiting on this approval card with the owner's
    decision. A run that is not waiting on it (already resumed, cancelled)
    is left alone."""
    run = (
        FlowRun.objects.select_related("version", "workspace", "requested_by")
        .filter(waiting_request_id=request_id, status=FlowRun.Status.WAITING)
        .first()
    )
    if run is None:
        return
    finished = engine.execute(run, resume={"request_id": request_id, "decision": decision})
    if finished.status in FlowRun.TERMINAL:
        services.record_finished(finished)


@shared_task(name="flows.tasks.tick")
def tick() -> int:
    """Every minute (beat): reap stuck runs, resume runs whose card was
    decided, start due scheduled flows, then drain the event-trigger queue
    (Phase 20 D3) -- outside any unattended context, so a run never starts
    a run itself."""
    services.reap_stuck_runs()
    started = services.run_due_schedules()
    return started + triggers.drain()


@shared_task(name="flows.tasks.prune")
def prune() -> int:
    """Daily (beat): drop old finished runs, processed trigger-queue rows
    older than 7 days, and purge flows trashed more than
    TRASH_RETENTION_DAYS ago (ADR-009)."""
    services.purge_expired_trashed_flows()
    triggers.prune()
    return services.prune_runs()

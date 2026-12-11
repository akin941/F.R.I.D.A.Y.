from celery import shared_task
from django.conf import settings

from flows import engine, polling, services, subflows, triggers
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
    if services.finished_by_this_call(finished):
        services.record_finished(finished)
    # Phase 21 D5: the engine's unattended context is closed here, so the
    # child's `execute_run` / the parent's `resume_parent` may be published.
    subflows.dispatch_after(finished)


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
    if services.finished_by_this_call(finished):
        services.record_finished(finished)
    subflows.dispatch_after(finished)


@shared_task(name="flows.tasks.resume_parent", time_limit=settings.FLOWS_RUN_TIMEOUT_S + 60)
def resume_parent(child_id: str, parent_id: str | None = None) -> None:
    """Phase 21 D5: resume the run waiting on this subflow child (payload:
    the child id; the parent id too when the child row is gone). A parent
    that is not waiting on it (already resumed, cancelled) is left alone."""
    finished = subflows.resume_parent(child_id, parent_id)
    if finished is None:
        return
    if services.finished_by_this_call(finished):
        services.record_finished(finished)
    subflows.dispatch_after(finished)


@shared_task(name="flows.tasks.tick")
def tick() -> int:
    """Every minute (beat): reap stuck runs, backfill missing
    `flow.run_finished` rows, resume runs whose card was decided, start due
    scheduled flows, then drain the event-trigger queue (Phase 20 D3) --
    outside any unattended context, so a run never starts a run itself."""
    services.reap_stuck_runs()
    # Phase 21 closeout: a worker that died between a run's terminal UPDATE
    # and its `flow.run_finished` row left none; record it (bounded).
    services.backfill_finished_audits()
    # Phase 21 D5: re-publish subflow children whose dispatch was lost (the
    # lost resumes are re-published by the reaper's `_resume_decided`).
    subflows.sweep()
    started = services.run_due_schedules()
    # Phase 20 D5: claim due poll flows and dispatch one poll task each
    # (the poll, not the tick, may start a run).
    polling.run_due_polls()
    return started + triggers.drain()


@shared_task(
    name="flows.tasks.poll_flow",
    # One read (bounded by the connector's own timeout) and at most one run
    # start; this hard limit ends a poll that never returns.
    time_limit=max(settings.CONNECTOR_READ_TIMEOUT_SECONDS, 30) * 2 + 60,
)
def poll_flow(flow_id: str) -> str:
    """Phase 20 D5: one poll of one poll-triggered flow (payload: the flow
    id only). A concurrent poll of the same flow ends `poll_busy` without
    reading."""
    return polling.poll(flow_id)


@shared_task(name="flows.tasks.prune")
def prune() -> int:
    """Daily (beat): drop old finished runs, processed trigger-queue rows
    older than 7 days, and purge flows trashed more than
    TRASH_RETENTION_DAYS ago (ADR-009)."""
    services.purge_expired_trashed_flows()
    triggers.prune()
    return services.prune_runs()

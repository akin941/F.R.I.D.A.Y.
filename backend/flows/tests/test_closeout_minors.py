"""Phase 21 closeout: the branch reviewers' minors.

- a worker that dies between a run's terminal UPDATE and `record_finished`
  leaves no `flow.run_finished` row and a redelivery no-ops: the tick
  backfills the row (once, bounded, never inside the grace, never for a
  cancelled run);
- a park (a card, a child) stamps the park time, so the child-missing grace
  and the lost-resume checks measure from the park, not the segment start;
- the stuck-run reaper and a still-running worker can both reach a run's end:
  the worker finishes only a run still `running`, so the reaper's `timeout`
  stands and `flow.run_finished` is recorded once.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from approvals.models import ApprovalRequest
from audit.models import AuditLog
from flows import engine, services, subflows, tasks
from flows.models import FlowRun
from flows.tests.test_subflows import (
    CARD,
    NOTE,
    SCHEDULE,
    approved,
    call,
    callee_trigger,
    child_of,
    gated_tool,  # noqa: F401 -- a fixture
    start,
)


def finished_rows(run, **metadata):
    rows = AuditLog.objects.filter(action="flow.run_finished", resource_id=str(run.pk))
    for key, value in metadata.items():
        rows = rows.filter(**{f"metadata__{key}": value})
    return rows.count()


@pytest.fixture
def leaf(owner, workspace):
    return approved(
        owner,
        workspace,
        callee_trigger(["who"], "t"),
        {"id": "t", "kind": "transform", "set": {"hi": "Merhaba {{ input.who }}"}},
        name="Selam",
    )


# --- (a) the missing `flow.run_finished` row is backfilled ------------------------------


def _dies_before_recording(monkeypatch):
    """The worker's process ends right after the terminal UPDATE committed:
    its `record_finished` never writes."""
    monkeypatch.setattr(services, "record_finished", lambda run, **kwargs: None)


@pytest.mark.django_db
def test_a_worker_dying_before_record_finished_is_backfilled_once(owner, workspace, monkeypatch):
    flow = approved(owner, workspace, SCHEDULE, NOTE)
    _dies_before_recording(monkeypatch)
    start(flow)
    monkeypatch.undo()
    run = FlowRun.objects.get(flow=flow)
    assert run.status == "succeeded" and run.finished_at is not None
    assert finished_rows(run) == 0
    # A redelivery of the task no-ops: the claim fails, nothing is recorded.
    tasks.execute_run(str(run.pk))
    assert finished_rows(run) == 0
    # Inside the grace the live worker's own write is never raced.
    assert services.backfill_finished_audits() == 0
    later = timezone.now() + timedelta(minutes=6)
    assert services.backfill_finished_audits(later) == 1
    assert finished_rows(run) == 1
    assert finished_rows(run, backfilled=True, status="succeeded") == 1
    # Idempotent: a second (or overlapping) tick writes nothing.
    assert services.backfill_finished_audits(later) == 0
    assert services.backfill_finished_audits(later + timedelta(minutes=1)) == 0
    assert finished_rows(run) == 1


@pytest.mark.django_db
def test_the_backfill_skips_recorded_cancelled_and_old_runs(owner, workspace, monkeypatch):
    flow = approved(owner, workspace, SCHEDULE, NOTE)
    recorded = start(flow)
    assert finished_rows(recorded) == 1
    cancelled = FlowRun.objects.create(
        workspace=workspace,
        flow=flow,
        version=recorded.version,
        trigger_kind="schedule",
        requested_by=owner,
        status=FlowRun.Status.CANCELLED,
        finished_at=timezone.now(),
    )
    old = FlowRun.objects.create(
        workspace=workspace,
        flow=flow,
        version=recorded.version,
        trigger_kind="schedule",
        requested_by=owner,
        status=FlowRun.Status.FAILED,
        error_code="internal",
        finished_at=timezone.now() - timedelta(days=3),
    )
    later = timezone.now() + timedelta(minutes=6)
    assert services.backfill_finished_audits(later) == 0
    assert (finished_rows(recorded), finished_rows(cancelled), finished_rows(old)) == (1, 0, 0)


@pytest.mark.django_db
def test_the_backfill_is_bounded_per_tick(owner, workspace, monkeypatch):
    monkeypatch.setattr(services, "FINISHED_AUDIT_BATCH", 3)
    flow = approved(owner, workspace, SCHEDULE, NOTE)
    version = flow.versions.get()
    for _ in range(5):
        FlowRun.objects.create(
            workspace=workspace,
            flow=flow,
            version=version,
            trigger_kind="schedule",
            requested_by=owner,
            status=FlowRun.Status.FAILED,
            error_code="internal",
            finished_at=timezone.now(),
        )
    later = timezone.now() + timedelta(minutes=6)
    assert services.backfill_finished_audits(later) == 3
    assert services.backfill_finished_audits(later) == 2
    assert services.backfill_finished_audits(later) == 0


@pytest.mark.django_db
def test_the_tick_runs_the_backfill(owner, workspace, monkeypatch):
    calls = []
    monkeypatch.setattr(services, "backfill_finished_audits", lambda: calls.append(1) or 0)
    tasks.tick()
    assert calls == [1]


# --- (b) a park stamps the park time ---------------------------------------------------


@pytest.mark.django_db
def test_a_child_park_stamps_the_park_time(owner, workspace, leaf, monkeypatch):
    """A segment that ran ten minutes before it parked: the child-missing
    grace and the lost-resume check measure from the park."""
    original = subflows.start_child

    def long_segment(parent, *args, **kwargs):
        FlowRun.objects.filter(pk=parent.pk).update(
            segment_started_at=timezone.now() - timedelta(minutes=10)
        )
        return original(parent, *args, **kwargs)

    monkeypatch.setattr(subflows, "start_child", long_segment)
    monkeypatch.setattr(subflows, "_publish_execute", lambda run_id: False)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    before_park = timezone.now()
    run = start(root)
    monkeypatch.undo()
    assert run.status == "waiting"
    assert run.segment_started_at >= before_park
    FlowRun.objects.filter(pk=child_of(run).pk).delete()
    # Measured from the park, the missing child is still inside the grace.
    assert subflows.redispatch_if_child_done(run.pk) is False
    assert subflows.lost_resumes(timezone.now(), older_than=timedelta(minutes=1)) == []
    # Past the grace from the park it is a lost wait.
    later = timezone.now() + timedelta(minutes=2)
    assert subflows.lost_resumes(later, older_than=timedelta(minutes=1)) == [str(run.pk)]


@pytest.mark.django_db
def test_a_card_park_stamps_the_park_time(owner, workspace, gated_tool):  # noqa: F811
    gated_tool("fake_send")
    flow = approved(owner, workspace, SCHEDULE, NOTE | {"id": "a"}, CARD, NOTE)
    run = start(flow)
    assert run.status == "waiting"
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    # The claim stamped the segment start before the card existed; the park
    # stamped it again after.
    assert run.segment_started_at >= card.created_at >= run.started_at


# --- (c) the reaper's result stands over a still-running worker -----------------------


@pytest.mark.django_db
def test_a_reaped_run_is_not_finished_again_by_its_worker(owner, workspace, monkeypatch, settings):
    settings.FLOWS_RUN_TIMEOUT_S = 60
    flow = approved(owner, workspace, SCHEDULE, NOTE)
    original = engine.Engine.run_top

    def reaped_mid_run(self, steps, context, start=0):
        FlowRun.objects.filter(pk=self.run.pk).update(
            segment_started_at=timezone.now() - timedelta(hours=1)
        )
        services.reap_stuck_runs()
        return original(self, steps, context, start=start)

    monkeypatch.setattr(engine.Engine, "run_top", reaped_mid_run)
    run = start(flow)
    assert (run.status, run.error_code) == ("failed", "timeout")
    assert run.messages == []
    assert finished_rows(run) == 1
    assert finished_rows(run, status="failed", error_code="timeout") == 1

"""Phase 21 branch 1 (ADR-025 decisions 1-3), the run-time edges of
subflows: dispatch only outside every unattended context (the Celery
publish guard connected), the tick's sweep and its 5-minute re-publish cap,
the wait-path holes (missing child, reaped child, the oldest waits first, a
callee re-approved or a parent disabled mid-wait), cancel and trash
cascades, the reaper measuring the current segment (`segment_started_at`,
with the `now` root unchanged), the API (role matrix, fields, 404s), D8's
constant-query flow list, and the concurrent-approval race on Postgres."""

import threading
import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from approvals.models import ApprovalRequest
from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from flows import services, subflows
from flows.models import Flow, FlowRun, FlowStepRun, FlowTriggerQueue
from flows.tests.test_subflows import (
    CARD,
    ERROR,
    MANUAL,
    NOTE,
    SCHEDULE,
    approve,
    approved,
    call,
    callee_trigger,
    child_of,
    create,
    decide,
    gated_tool,  # noqa: F401 -- a fixture
    new_version,
    problem_codes,
    start,
    step_row,
)
from flows.tests.test_views import MATRIX, principals  # noqa: F401 -- a fixture
from workspaces.models import Workspace

BASE = "/api/v1/flows"


def denials(effect):
    return AuditLog.objects.filter(
        action="proactive.unattended_denied", metadata__effect=effect
    ).count()


@pytest.fixture
def leaf(owner, workspace):
    return approved(
        owner,
        workspace,
        callee_trigger(["who"], "t"),
        {"id": "t", "kind": "transform", "set": {"hi": "Merhaba {{ input.who }}"}},
        name="Selam",
    )


@pytest.fixture
def carded(owner, workspace, gated_tool):  # noqa: F811
    gated_tool("fake_send")
    return approved(owner, workspace, callee_trigger(), CARD, NOTE, name="Kartlı")


# --- dispatch outside every context ----------------------------------------------


@pytest.mark.django_db
def test_the_full_tree_runs_with_the_publish_guard_connected(owner, workspace, fake_reads):
    from celery.signals import before_task_publish, task_prerun

    uids = {key[0] for key, _ in task_prerun.receivers + before_task_publish.receivers}
    assert {"proactive.guard_prerun", "proactive.guard_publish"} <= uids
    fake_reads("fake_k")
    callee = approved(
        owner,
        workspace,
        callee_trigger([], "r"),
        {"id": "r", "kind": "read", "tool": "fake_k", "args": {"q": "x"}},
    )
    root = approved(owner, workspace, SCHEDULE, call(callee), NOTE)
    run = start(root)
    assert (run.status, run.messages) == ("succeeded", ["bitti"])
    assert child_of(run).status == "succeeded"
    assert denials("celery_dispatch") == 0
    assert not AuditLog.objects.filter(action="proactive.unattended_denied").exists()


@pytest.mark.django_db
def test_a_publish_from_inside_the_run_is_denied(owner, workspace, leaf, monkeypatch):
    """Why the design is as it is: `start_child` runs inside the parent's
    context, where the guard denies every flows task."""
    original = subflows.start_child

    def publishing(*args, **kwargs):
        child = original(*args, **kwargs)
        subflows._publish_execute(child.pk)
        return child

    monkeypatch.setattr(subflows, "start_child", publishing)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"))
    run = start(root)
    assert (run.status, run.error_code) == ("failed", "unattended_denied")
    assert denials("celery_dispatch") == 1
    with pytest.raises(UnattendedDenied):
        with unattended_run(
            "flowrun:x", allowed_purposes=frozenset(), on_denied=lambda denial: None
        ):
            subflows._publish_execute(uuid.uuid4())


@pytest.mark.django_db
def test_a_lost_child_publish_is_recovered_by_the_sweep_once(owner, workspace, leaf, monkeypatch):
    from flows.tasks import execute_run

    monkeypatch.setattr(subflows, "_publish_execute", lambda run_id: False)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    run = start(root)
    child = child_of(run)
    assert (run.status, child.status) == ("waiting", "queued")
    monkeypatch.undo()
    published = []
    monkeypatch.setattr(execute_run, "delay", lambda run_id: published.append(run_id))
    t0 = timezone.now()
    assert subflows.sweep(t0) == 0  # within the first minute
    for minutes in (2, 3, 4):
        subflows.sweep(t0 + timedelta(minutes=minutes))
    assert published == [str(child.pk)]
    subflows.sweep(t0 + timedelta(minutes=8))
    assert published == [str(child.pk)] * 2
    monkeypatch.undo()
    FlowRun.objects.filter(pk=child.pk).update(republished_at=None)
    assert subflows.sweep(t0 + timedelta(minutes=9)) == 1
    run.refresh_from_db()
    assert (run.status, run.messages) == ("succeeded", ["bitti"])


@pytest.mark.django_db
def test_a_lost_resume_is_recovered_by_the_tick_exactly_once(owner, workspace, leaf, monkeypatch):
    from flows import tasks

    monkeypatch.setattr(subflows, "_publish_resume", lambda child_id, parent_id=None: False)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    run = start(root)
    child = child_of(run)
    assert (run.status, child.status) == ("waiting", "succeeded")
    monkeypatch.undo()
    # Just finished: the tick leaves it to the normal dispatch.
    assert subflows.redispatch_if_child_done(run.pk) is False
    later = timezone.now() + timedelta(minutes=2)
    calls = []
    real = tasks.resume_parent.delay
    monkeypatch.setattr(tasks.resume_parent, "delay", lambda *a: calls.append(a))
    # Two overlapping sweeps publish once (the `republished_at` claim) ...
    assert subflows.redispatch_if_child_done(run.pk, later) is True
    assert subflows.redispatch_if_child_done(run.pk, later) is False
    assert calls == [(str(child.pk), str(run.pk))]
    # ... and two deliveries resume once (the parent's claim filter).
    tasks.resume_parent(str(child.pk))
    tasks.resume_parent(str(child.pk))
    run.refresh_from_db()
    assert (run.status, run.messages) == ("succeeded", ["bitti"])
    assert run.step_count == 3
    assert real is not None


@pytest.mark.django_db
def test_the_tick_resumes_a_parent_whose_child_finished_long_ago(
    owner, workspace, leaf, monkeypatch
):
    from flows.tasks import tick

    monkeypatch.setattr(subflows, "_publish_resume", lambda child_id, parent_id=None: False)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    run = start(root)
    monkeypatch.undo()
    FlowRun.objects.filter(pk=child_of(run).pk).update(
        finished_at=timezone.now() - timedelta(minutes=3)
    )
    tick()
    run.refresh_from_db()
    assert run.status == "succeeded"


# --- wait-path holes ----------------------------------------------------------------


@pytest.mark.django_db
def test_a_waiting_parent_whose_child_is_gone_ends_subflow_failed(
    owner, workspace, leaf, monkeypatch
):
    monkeypatch.setattr(subflows, "_publish_execute", lambda run_id: False)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    run = start(root)
    child = child_of(run)
    monkeypatch.undo()
    FlowRun.objects.filter(pk=child.pk).delete()
    # `updated_at` is never bumped by the park's `.update()`: an old value
    # alone is not a stale wait -- the segment start is what counts.
    FlowRun.objects.filter(pk=run.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    assert subflows.redispatch_if_child_done(run.pk) is False
    assert subflows.lost_resumes(timezone.now(), older_than=timedelta(minutes=1)) == []
    FlowRun.objects.filter(pk=run.pk).update(
        segment_started_at=timezone.now() - timedelta(minutes=2)
    )
    assert subflows.lost_resumes(timezone.now(), older_than=timedelta(minutes=1)) == [str(run.pk)]
    assert subflows.redispatch_if_child_done(run.pk) is True
    run.refresh_from_db()
    assert (run.status, run.error_code) == ("failed", "subflow_failed")
    assert step_row(run).output["status"] == "missing"


def finished_rows(run):
    return AuditLog.objects.filter(action="flow.run_finished", resource_id=str(run.pk)).count()


@pytest.mark.django_db
def test_run_finished_is_recorded_once_per_run(owner, workspace, leaf, monkeypatch):
    """`record_finished` follows the conditional `finished_at` write: a
    duplicate `execute_run` delivery and a duplicate resume that loses the
    claim record no second `flow.run_finished` row."""
    from flows import engine, tasks

    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    run = start(root)
    child = child_of(run)
    assert (run.status, child.status) == ("succeeded", "succeeded")
    assert (finished_rows(run), finished_rows(child)) == (1, 1)
    tasks.execute_run(str(child.pk))  # a duplicate delivery
    tasks.execute_run(str(run.pk))
    tasks.resume_parent(str(child.pk))  # the parent is no longer waiting
    stale = FlowRun.objects.get(pk=run.pk)
    lost = engine.execute(
        stale,
        resume={"child_run": str(child.pk), "outcome": "succeeded", "output": {}, "budget": {}},
    )
    assert lost.finished_now is False and not services.finished_by_this_call(lost)
    # A duplicate resume that got past the waiting filter but lost the claim.
    monkeypatch.setattr(subflows, "resume_parent", lambda child_id, parent_id=None: lost)
    tasks.resume_parent(str(child.pk))
    assert (finished_rows(run), finished_rows(child)) == (1, 1)


@pytest.mark.django_db
def test_the_sweep_handles_the_oldest_fifty_waits_first(owner, workspace, leaf, monkeypatch):
    caller = create(owner, workspace, MANUAL, call(leaf, who="Ada"))
    now = timezone.now()
    made = []
    for index in range(60):
        run = FlowRun.objects.create(
            workspace=workspace,
            flow=caller,
            version=caller.versions.get(),
            trigger_kind="manual",
            requested_by=owner,
            status=FlowRun.Status.WAITING,
            state={"subflow_step": "call", "child_run": str(uuid.uuid4()), "next": 1},
        )
        # Newest first in creation order, so the cut is by age, not by id.
        # The wait's age is its segment start; `updated_at` (never bumped by
        # a queryset update) runs the other way and must not decide.
        FlowRun.objects.filter(pk=run.pk).update(
            segment_started_at=now - timedelta(minutes=index),
            updated_at=now - timedelta(hours=2) + timedelta(minutes=index),
        )
        made.append(run.pk)
    seen = []
    monkeypatch.setattr(subflows, "redispatch_if_child_done", lambda run_id: seen.append(run_id))
    services._resume_decided(workspace)
    assert seen == list(reversed(made))[:50]


@pytest.mark.django_db
def test_a_reaped_child_resumes_its_parent_without_budget_out(owner, workspace, leaf, monkeypatch):
    monkeypatch.setattr(subflows, "_publish_execute", lambda run_id: False)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    run = start(root)
    child = child_of(run)
    monkeypatch.undo()
    FlowRun.objects.filter(pk=child.pk).update(created_at=timezone.now() - timedelta(hours=1))
    services.reap_stuck_runs()
    child.refresh_from_db()
    assert (child.status, child.error_code) == ("failed", "timeout")
    assert "budget_out" not in child.subflow
    assert subflows.redispatch_if_child_done(run.pk, timezone.now() + timedelta(minutes=2))
    run.refresh_from_db()
    assert (run.status, run.error_code) == ("failed", "subflow_failed")
    assert step_row(run).output["subflow_error_code"] == "timeout"


@pytest.mark.django_db
@pytest.mark.parametrize("root_kind", ["schedule", "manual"])
def test_a_callee_re_approved_while_its_child_waits_on_a_card(
    owner, workspace, carded, root_kind, django_capture_on_commit_callbacks
):
    handler = approved(owner, workspace, ERROR, name="Hata")
    trigger = SCHEDULE if root_kind == "schedule" else MANUAL
    root = approved(owner, workspace, trigger, call(carded), NOTE, name="Kök")
    services.update_flow(
        root, actor=owner, channel=CHANNEL_WEB, fields={"error_flow": str(handler.pk)}
    )
    if root_kind == "schedule":
        run = start(root)
    else:
        run = services.request_run(root, actor=owner, channel=CHANNEL_WEB)
        run.refresh_from_db()
    child = child_of(run)
    card = ApprovalRequest.objects.get(pk=child.waiting_request_id)
    approve(owner, carded, new_version(owner, carded, callee_trigger(), CARD))
    decide(card, "approve", owner, django_capture_on_commit_callbacks)
    run.refresh_from_db()
    child.refresh_from_db()
    assert (child.status, child.error_code) == ("failed", "not_approved")
    row = step_row(run)
    assert (row.status, row.error_code) == ("failed", "subflow_failed")
    assert row.output["subflow_error_code"] == "not_approved"
    if root_kind == "schedule":
        assert (run.status, run.error_code) == ("failed", "allowlist_drift")
        error_row = FlowTriggerQueue.objects.get()
        assert (error_row.kind, error_row.flow_id) == ("error", handler.pk)
        assert error_row.input["failed"]["subflow_error_code"] == "not_approved"
    else:
        # An attended root is not re-verified; it ends on its child.
        assert (run.status, run.error_code) == ("failed", "subflow_failed")
        assert not FlowTriggerQueue.objects.exists()


@pytest.mark.django_db
def test_a_parent_disabled_while_waiting_fails_and_its_child_completes(
    owner, workspace, carded, django_capture_on_commit_callbacks
):
    root = approved(owner, workspace, SCHEDULE, call(carded), NOTE)
    run = start(root)
    child = child_of(run)
    services.update_flow(root, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    card = ApprovalRequest.objects.get(pk=child.waiting_request_id)
    decide(card, "approve", owner, django_capture_on_commit_callbacks)
    run.refresh_from_db()
    child.refresh_from_db()
    assert child.status == "succeeded"
    assert (run.status, run.error_code) == ("failed", "flow_disabled")


# --- cancel and trash -----------------------------------------------------------------


@pytest.mark.django_db
def test_cancelling_the_parent_cancels_the_child_first_parent_and_revokes_its_card(
    owner, workspace, carded, django_capture_on_commit_callbacks
):
    root = approved(owner, workspace, SCHEDULE, call(carded), NOTE)
    run = start(root)
    child = child_of(run)
    card = ApprovalRequest.objects.get(pk=child.waiting_request_id)
    with django_capture_on_commit_callbacks(execute=True):
        services.cancel_run(run, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    child.refresh_from_db()
    card.refresh_from_db()
    # The parent stays the owner's cancel; it is never resumed by its child.
    assert (run.status, run.error_code) == ("cancelled", "")
    assert child.status == "cancelled"
    assert card.status == ApprovalRequest.Status.EXPIRED


@pytest.mark.django_db
def test_cancelling_the_child_ends_the_parent_subflow_cancelled(
    owner, workspace, carded, django_capture_on_commit_callbacks
):
    root = approved(owner, workspace, SCHEDULE, call(carded), NOTE)
    run = start(root)
    child = child_of(run)
    with django_capture_on_commit_callbacks(execute=True):
        services.cancel_run(child, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert (run.status, run.error_code) == ("cancelled", "subflow_cancelled")
    assert step_row(run).error_code == "subflow_cancelled"


@pytest.mark.django_db
def test_trashing_the_callee_cancels_its_runs_and_drifts_its_callers(
    owner, workspace, carded, django_capture_on_commit_callbacks
):
    root = approved(owner, workspace, SCHEDULE, call(carded), NOTE)
    run = start(root)
    child = child_of(run)
    with django_capture_on_commit_callbacks(execute=True):
        services.trash_flow(carded, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    child.refresh_from_db()
    assert child.status == "cancelled"
    # The unattended root re-verifies on resume: the trashed callee is drift.
    assert (run.status, run.error_code) == ("failed", "allowlist_drift")
    assert step_row(run).error_code == "subflow_cancelled"
    again = start(root)
    assert (again.status, again.error_code) == ("failed", "allowlist_drift")


# --- segments: the reaper and the `now` root ------------------------------------------


@pytest.mark.django_db
def test_now_is_stable_across_a_pause(
    owner,
    workspace,
    gated_tool,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    gated_tool("fake_send")
    flow = create(
        owner,
        workspace,
        MANUAL,
        {"id": "a", "kind": "transform", "set": {"t": "{{ now }}"}},
        CARD,
        {"id": "b", "kind": "transform", "set": {"t": "{{ now }}"}},
    )
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    first_start = run.started_at
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    decide(card, "approve", owner, django_capture_on_commit_callbacks)
    run.refresh_from_db()
    assert run.status == "succeeded"
    before = FlowStepRun.objects.get(run=run, step_id="a").output["t"]
    after = FlowStepRun.objects.get(run=run, step_id="b").output["t"]
    assert before == after
    assert run.started_at == first_start
    assert run.segment_started_at > run.started_at


@pytest.mark.django_db
def test_the_reaper_measures_the_current_segment(owner, workspace, leaf, settings):
    settings.FLOWS_RUN_TIMEOUT_S = 300  # cutoff: 660 s
    caller = create(owner, workspace, MANUAL, NOTE)
    now = timezone.now()

    def running(segment_minutes_ago):
        return FlowRun.objects.create(
            workspace=workspace,
            flow=caller,
            version=caller.versions.get(),
            trigger_kind="manual",
            requested_by=owner,
            status=FlowRun.Status.RUNNING,
            # Parked for 20 minutes before this segment.
            started_at=now - timedelta(minutes=25),
            segment_started_at=now - timedelta(minutes=segment_minutes_ago),
        )

    healthy = running(5)
    stuck = running(15)
    legacy = FlowRun.objects.create(
        workspace=workspace,
        flow=caller,
        version=caller.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status=FlowRun.Status.RUNNING,
        started_at=now - timedelta(minutes=25),
    )
    services.reap_stuck_runs()
    for run in (healthy, stuck, legacy):
        run.refresh_from_db()
    assert healthy.status == "running"
    assert (stuck.status, stuck.error_code) == ("failed", "timeout")
    assert (legacy.status, legacy.error_code) == ("failed", "timeout")


@pytest.mark.django_db
def test_a_child_resume_claim_starts_a_new_segment(owner, workspace, leaf, monkeypatch):
    monkeypatch.setattr(subflows, "_publish_resume", lambda child_id, parent_id=None: False)
    root = approved(owner, workspace, SCHEDULE, call(leaf, who="Ada"), NOTE)
    run = start(root)
    monkeypatch.undo()
    first = run.started_at
    FlowRun.objects.filter(pk=run.pk).update(
        started_at=first - timedelta(minutes=20), segment_started_at=first - timedelta(minutes=20)
    )
    from flows.tasks import resume_parent

    resume_parent(str(child_of(run).pk))
    run.refresh_from_db()
    assert run.status == "succeeded"
    assert run.started_at == first - timedelta(minutes=20)
    assert run.segment_started_at > first


# --- API ------------------------------------------------------------------------------


def _pair(owner, workspace, *, name="P"):
    """A waiting parent (manual draft) on a queued child, written directly."""
    target = approved(owner, workspace, callee_trigger(), name=f"{name}-K")
    caller = create(owner, workspace, MANUAL, call(target), NOTE, name=name)
    parent = FlowRun.objects.create(
        workspace=workspace,
        flow=caller,
        version=caller.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status=FlowRun.Status.WAITING,
        started_at=timezone.now(),
    )
    child = FlowRun.objects.create(
        workspace=workspace,
        flow=target,
        version=target.versions.get(status="approved"),
        trigger_kind="subflow",
        requested_by=owner,
        parent_run=parent,
        trigger_depth=1,
        subflow={"parent_step": "call", "budget_in": {"executed": 1}},
    )
    FlowRun.objects.filter(pk=parent.pk).update(
        state={
            "steps": {},
            "next": 1,
            "executed": 1,
            "position": 1,
            "messages": [],
            "subflow_step": "call",
            "child_run": str(child.pk),
        }
    )
    FlowStepRun.objects.create(
        run=parent,
        step_id="call",
        path="call",
        kind="subflow",
        position=0,
        status="succeeded",
        output={"run_id": str(child.pk), "status": "running"},
    )
    return caller, target, parent, child


RUN_ENDPOINTS = {
    "subflow-targets": lambda c, q, pair: c.get(f"{BASE}/subflow-targets{q}"),
    "detail:callee": lambda c, q, pair: c.get(f"{BASE}/{pair[1].pk}"),
    "run:parent": lambda c, q, pair: c.get(f"{BASE}/runs/{pair[2].pk}"),
    "run:child": lambda c, q, pair: c.get(f"{BASE}/runs/{pair[3].pk}"),
    "runs:list": lambda c, q, pair: c.get(f"{BASE}/{pair[1].pk}/runs"),
    "cancel:parent": lambda c, q, pair: c.post(f"{BASE}/runs/{pair[2].pk}/cancel"),
    "cancel:child": lambda c, q, pair: c.post(f"{BASE}/runs/{pair[3].pk}/cancel"),
    "review:caller": lambda c, q, pair: c.get(
        f"{BASE}/{pair[0].pk}/versions/{pair[0].versions.get().pk}/review"
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("endpoint", sorted(RUN_ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, owner, workspace, firm, endpoint, principal, expected):  # noqa: F811
    firm_side = principal in ("owner-firm", "firm-member")
    target = firm if firm_side else workspace
    pair = _pair(owner, target)
    client = principals(principal)
    response = RUN_ENDPOINTS[endpoint](client, f"?workspace={target.pk}", pair)
    assert response.status_code == expected, response.content
    statuses = {r.pk: r.status for r in FlowRun.objects.filter(pk__in=[pair[2].pk, pair[3].pk])}
    if expected != 200:
        assert statuses == {pair[2].pk: "waiting", pair[3].pk: "queued"}
    elif endpoint == "cancel:parent":
        assert statuses == {pair[2].pk: "cancelled", pair[3].pk: "cancelled"}
    elif endpoint == "cancel:child":
        assert statuses[pair[3].pk] == "cancelled"
        assert FlowRun.objects.get(pk=pair[2].pk).error_code == "subflow_cancelled"


@pytest.mark.django_db
def test_another_users_runs_and_flows_are_404(owner, workspace, member, web_client):
    """Only the owner writes flows, so the pair is made in the owner's
    workspace and moved into another user's (rows a forged id could name)."""
    foreign_ws = Workspace.objects.get(owner=member)
    caller, target, parent, child = _pair(owner, workspace)
    Flow.objects.filter(pk__in=[caller.pk, target.pk]).update(workspace=foreign_ws)
    FlowRun.objects.filter(pk__in=[parent.pk, child.pk]).update(workspace=foreign_ws)
    client = web_client(owner)
    for url in (
        f"{BASE}/runs/{parent.pk}",
        f"{BASE}/runs/{child.pk}",
        f"{BASE}/{target.pk}",
    ):
        assert client.get(url).status_code == 404, url
    assert client.post(f"{BASE}/runs/{child.pk}/cancel").status_code == 404
    response = client.get(f"{BASE}/subflow-targets?workspace={foreign_ws.pk}")
    assert response.status_code == 404


@pytest.mark.django_db
def test_the_api_fields(owner, workspace, firm, web_client):
    caller, target, parent, child = _pair(owner, workspace)
    approved_caller = approved(owner, workspace, SCHEDULE, call(target), name="Onaylı")
    off = approved(owner, workspace, callee_trigger(["a"], ""), name="Kapalı")
    services.update_flow(off, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    create(owner, workspace, callee_trigger(), name="Taslak")
    approved(owner, firm, callee_trigger(), name="Firma")
    client = web_client(owner)
    targets = client.get(f"{BASE}/subflow-targets?workspace={workspace.pk}").json()["targets"]
    assert targets == [
        {"id": str(target.pk), "name": "P-K", "version": 1, "inputs": [], "output": ""}
    ]
    detail = client.get(f"{BASE}/{target.pk}").json()
    assert detail["called_by"] == [{"id": str(approved_caller.pk), "name": "Onaylı"}]
    assert detail["subflow_warning"] == ""
    assert client.get(f"{BASE}/{approved_caller.pk}").json()["subflow_warning"] == ""
    listed = client.get(f"{BASE}?workspace={workspace.pk}").json()["flows"]
    assert all(row["called_by"] == [] and row["subflow_warning"] == "" for row in listed)
    body = client.get(f"{BASE}/runs/{child.pk}").json()
    assert body["parent_run"] == {
        "id": str(parent.pk),
        "flow": str(caller.pk),
        "flow_name": "P",
        "step_id": "call",
    }
    assert body["subflow_runs"] == []
    body = client.get(f"{BASE}/runs/{parent.pk}").json()
    assert body["parent_run"] is None
    assert body["subflow_runs"] == [
        {
            "id": str(child.pk),
            "flow": str(target.pk),
            "flow_name": "P-K",
            "status": "queued",
            "step_id": "call",
        }
    ]
    runs = client.get(f"{BASE}/{target.pk}/runs").json()["runs"]
    assert runs[0]["parent_run"] == str(parent.pk)


@pytest.mark.django_db
def test_subflow_targets_follow_the_approved_versions_trigger(owner, workspace, web_client):
    """A callable flow with a newer, differently-triggered draft stays
    listed (its approved version still says `subflow`); the stored
    `Flow.trigger_kind` column does not decide either way."""
    target = approved(owner, workspace, callee_trigger(["who"], ""), name="Hedef")
    new_version(owner, target, MANUAL, NOTE)
    other = approved(owner, workspace, SCHEDULE, NOTE, name="Zamanlı")
    Flow.objects.filter(pk=target.pk).update(trigger_kind="manual")
    Flow.objects.filter(pk=other.pk).update(trigger_kind="subflow")
    client = web_client(owner)
    targets = client.get(f"{BASE}/subflow-targets?workspace={workspace.pk}").json()["targets"]
    assert targets == [
        {"id": str(target.pk), "name": "Hedef", "version": 1, "inputs": ["who"], "output": ""}
    ]


@pytest.mark.django_db
def test_the_subflow_warning_codes(owner, workspace, leaf, web_client):
    caller = approved(owner, workspace, SCHEDULE, call(leaf, who="a"))
    client = web_client(owner)

    def warning():
        return client.get(f"{BASE}/{caller.pk}").json()["subflow_warning"]

    services.update_flow(leaf, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    assert warning() == "subflow_unavailable"
    services.update_flow(leaf, actor=owner, channel=CHANNEL_WEB, fields={"enabled": True})
    approve(
        owner,
        leaf,
        new_version(
            owner,
            leaf,
            callee_trigger(["who"], "t"),
            {"id": "t", "kind": "transform", "set": {"hi": "Başka"}},
        ),
    )
    assert warning() == "subflow_drift"
    services.retire_version(leaf.versions.get(status="approved"), actor=owner, channel=CHANNEL_WEB)
    assert warning() == "subflow_not_callable"


@pytest.mark.django_db
def test_a_subflow_step_is_saved_and_reviewed_over_the_api(owner, workspace, leaf, web_client):
    client = web_client(owner)
    flow = create(owner, workspace, MANUAL, NOTE)
    response = client.post(
        f"{BASE}/{flow.pk}/versions",
        {"definition": {"schema": 1, "trigger": MANUAL, "steps": [call(leaf, who="x")]}},
        format="json",
    )
    assert response.status_code == 201, response.content
    version_id = response.json()["id"]
    review = client.get(f"{BASE}/{flow.pk}/versions/{version_id}/review").json()["review"]
    assert review["approvable"] is True
    assert review["subflows"][0]["flow_id"] == str(leaf.pk)
    response = client.post(
        f"{BASE}/{flow.pk}/versions/{version_id}/approve",
        {"sha256": review["sha256"], "allowlist_hash": review["allowlist_hash"]},
        format="json",
    )
    assert response.status_code == 200, response.content
    bad = client.post(
        f"{BASE}/{flow.pk}/versions",
        {"definition": {"schema": 1, "trigger": MANUAL, "steps": [call(str(uuid.uuid4()))]}},
        format="json",
    )
    assert bad.status_code == 400
    assert bad.json()["problems"] == [{"path": "steps[0].flow", "code": "subflow_invalid"}]


# --- D8: one query for the error flow warnings ---------------------------------------


@pytest.mark.django_db
def test_the_flow_list_costs_the_same_for_one_and_ten_flows(owner, workspace, web_client):
    handler = approved(owner, workspace, ERROR, name="Hata")
    not_error = approved(owner, workspace, MANUAL, name="Hata değil")
    off = approved(owner, workspace, ERROR, name="Kapalı")
    services.update_flow(off, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    targets = [handler, not_error, off]
    client = web_client(owner)

    def make(count, prefix):
        made = []
        for index in range(count):
            flow = create(owner, workspace, MANUAL, name=f"{prefix}{index}")
            services.update_flow(
                flow,
                actor=owner,
                channel=CHANNEL_WEB,
                fields={"error_flow": str(targets[index % 3].pk)},
            )
            made.append(flow)
        return made

    def measure():
        with CaptureQueriesContext(connection) as ctx:
            response = client.get(f"{BASE}?workspace={workspace.pk}")
        assert response.status_code == 200
        return len(ctx.captured_queries), response.json()["flows"]

    make(1, "a")
    one, _ = measure()
    make(9, "b")
    ten, rows = measure()
    assert one == ten
    expected = {
        str(f.pk): services.error_flow_warning(Flow.objects.get(pk=f.pk))
        for f in Flow.objects.filter(workspace=workspace)
    }
    assert {row["id"]: row["error_flow_warning"] for row in rows} == expected
    assert {"", "not_error_flow", "error_flow_disabled"} <= set(expected.values())
    # The trash list too.
    trashed = make(1, "t")[0]
    services.trash_flow(trashed, actor=owner, channel=CHANNEL_WEB)
    response = client.get(f"{BASE}/trash?workspace={workspace.pk}")
    assert response.json()["flows"][0]["error_flow_warning"] == ""


@pytest.mark.django_db
def test_a_trashed_error_flow_target_is_disabled_in_the_list(owner, workspace, web_client):
    handler = approved(owner, workspace, ERROR, name="Hata")
    source = create(owner, workspace, MANUAL, name="Kaynak")
    services.update_flow(
        source, actor=owner, channel=CHANNEL_WEB, fields={"error_flow": str(handler.pk)}
    )
    services.trash_flow(handler, actor=owner, channel=CHANNEL_WEB)
    rows = web_client(owner).get(f"{BASE}?workspace={workspace.pk}").json()["flows"]
    assert {r["id"]: r["error_flow_warning"] for r in rows}[str(source.pk)] == (
        "error_flow_disabled"
    )


# --- the concurrent approval race (real Postgres) ------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_concurrent_approvals_cannot_each_close_half_a_cycle(owner, workspace):
    a = approved(owner, workspace, callee_trigger(), name="A")
    b = approved(owner, workspace, callee_trigger(), name="B")
    a2 = new_version(owner, a, callee_trigger(), call(b))
    b2 = new_version(owner, b, callee_trigger(), call(a))
    reviews = {
        version.pk: services.preview_version(version, actor=owner)["allowlist_hash"]
        for version in (a2, b2)
    }
    barrier = threading.Barrier(2)
    outcomes = {}

    def approve_in_thread(version):
        try:
            barrier.wait(timeout=10)
            services.approve_version(
                version,
                actor=owner,
                channel=CHANNEL_WEB,
                sha256=version.sha256,
                allowlist_hash=reviews[version.pk],
            )
            outcomes[version.pk] = "approved"
        except services.FlowsError as exc:
            outcomes[version.pk] = problem_codes(exc) or {exc.code}
        finally:
            connection.close()

    threads = [threading.Thread(target=approve_in_thread, args=(v,)) for v in (a2, b2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(map(str, outcomes.values())) == sorted(["approved", str({"subflow_cycle"})])

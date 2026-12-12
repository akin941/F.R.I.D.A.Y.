"""Phase 20 D3 (ADR-024 decisions 2-3): event triggers -- the schema and
its workspace checks, the one writer of the match columns, the subscriber
(one SELECT, one INSERT), the in-process `flows.run_finished` rows, depth
captured at emit time, the drain (skip_locked, drop codes, caps) and the
loop rules.

The flows conftest makes `flows.services`' own `on_commit` immediate (runs
dispatch and execute at once, Celery being eager); `core.events` uses the
real `on_commit`, captured with `django_capture_on_commit_callbacks`."""

import uuid
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.utils import timezone

from approvals.models import ApprovalRequest
from approvals.tasks import _expire_one
from audit.models import AuditLog
from audit.unattended import DenialRecorder
from core import events
from core.channels import CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from flows import services, triggers
from flows.event_kinds import RUN_FINISHED
from flows.models import Flow, FlowRun, FlowStepRun, FlowTriggerQueue
from tools import registry
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

NOTIFY = {"id": "n", "kind": "notify", "text": "{{ input.event.kind | default:none }}"}
NODES = "nodes.came_online"
DECIDED = "approvals.decided"


def definition(trigger, *steps):
    return {"schema": 1, "trigger": trigger, "steps": list(steps or (NOTIFY,))}


def event(kind, subject="", condition=""):
    return {"kind": "event", "event": kind, "subject": subject, "condition": condition}


def create(owner, workspace, trigger, *steps, name="E"):
    return services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name=name,
        definition=definition(trigger, *steps),
    )


def approve(owner, flow, version=None):
    version = version or flow.versions.order_by("-number").first()
    preview = services.preview_version(version, actor=owner)
    services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=version.sha256,
        allowlist_hash=preview["allowlist_hash"],
    )
    flow.refresh_from_db()
    return flow


def approved(owner, workspace, trigger, *steps, name="E"):
    return approve(owner, create(owner, workspace, trigger, *steps, name=name))


def problems_of(exc):
    return {code for _, code in exc.value.problems}


def emit(kind, workspace, subject=None, attrs=None):
    return events.emit(
        kind, workspace_id=workspace.pk, subject=subject or uuid.uuid4(), attrs=attrs or {}
    )


@pytest.fixture
def gated_tool():
    made = []

    def make(name):
        spec = registry.ToolSpec(
            name=name,
            gated=True,
            create_execution=lambda request: "exec-1",
            dispatch=lambda execution_id: None,
            proposable=True,
        )
        registry.register_tool(spec)
        made.append(name)

    yield make
    for name in made:
        registry.unregister_tool(name)


CARD = {"id": "card", "kind": "approval", "tool": "fake_send", "args": {"to": "ekip"}}


# --- schema -------------------------------------------------------------------


def test_an_event_trigger_is_accepted_and_hashed(owner, workspace):
    flow = create(owner, workspace, event(NODES))
    version = flow.versions.get()
    assert version.definition["trigger"] == event(NODES)
    other = create(owner, workspace, event(NODES, condition=""), name="F")
    assert other.versions.get().sha256 == version.sha256


@pytest.mark.parametrize(
    ("trigger", "code"),
    [
        (event("nodes.gone"), "unknown_event"),
        (event("intents.fired"), "unknown_event"),
        ({"kind": "event"}, "unknown_event"),
        (event(DECIDED, condition="decision=maybe"), "bad_condition"),
        (event(NODES, condition="status=ok"), "bad_condition"),
        ({**event(NODES), "every_minutes": 5}, "unknown_keys"),
        (event(NODES, subject="not an id!"), "subject_invalid"),
    ],
)
def test_bad_event_triggers(owner, workspace, trigger, code):
    with pytest.raises(services.FlowsError) as exc:
        create(owner, workspace, trigger)
    assert code in problems_of(exc)


def test_a_subject_from_another_workspace_is_refused(owner, workspace, firm):
    foreign = create(owner, firm, {"kind": "manual"}, name="Firm")
    with pytest.raises(services.FlowsError) as exc:
        create(owner, workspace, event(RUN_FINISHED, subject=str(foreign.pk)))
    assert problems_of(exc) == {"subject_invalid"}
    with pytest.raises(services.FlowsError) as exc:
        create(owner, workspace, event(RUN_FINISHED, subject=str(uuid.uuid4())))
    assert problems_of(exc) == {"subject_invalid"}


def test_a_flow_cannot_watch_its_own_runs(owner, workspace):
    flow = create(owner, workspace, {"kind": "manual"})
    with pytest.raises(services.FlowsError) as exc:
        services.create_version(
            flow,
            actor=owner,
            channel=CHANNEL_WEB,
            definition=definition(event(RUN_FINISHED, subject=str(flow.pk))),
        )
    assert problems_of(exc) == {"self_trigger"}


@pytest.mark.parametrize("condition", ["", "decision=expired"])
def test_an_approval_flow_watching_expiry_is_a_loop_shape(owner, workspace, gated_tool, condition):
    gated_tool("fake_send")
    with pytest.raises(services.FlowsError) as exc:
        create(owner, workspace, event(DECIDED, condition=condition), CARD)
    assert problems_of(exc) == {"loop_shape"}


@pytest.mark.parametrize("condition", ["decision=approved", "decision=rejected"])
def test_an_approval_flow_may_watch_owner_decisions(owner, workspace, gated_tool, condition):
    gated_tool("fake_send")
    flow = approved(owner, workspace, event(DECIDED, condition=condition), CARD)
    assert flow.trigger_condition == condition


def test_approval_re_checks_the_subject(owner, workspace):
    watched = create(owner, workspace, {"kind": "manual"}, name="W")
    flow = create(owner, workspace, event(RUN_FINISHED, subject=str(watched.pk)))
    services.trash_flow(watched, actor=owner, channel=CHANNEL_WEB)
    version = flow.versions.get()
    preview = services.preview_version(version, actor=owner)
    assert {p["code"] for p in preview["problems"]} == {"subject_invalid"}
    with pytest.raises(services.FlowsError) as exc:
        services.approve_version(
            version,
            actor=owner,
            channel=CHANNEL_WEB,
            sha256=version.sha256,
            allowlist_hash=preview["allowlist_hash"],
        )
    assert problems_of(exc) == {"subject_invalid"}


# --- the match columns ----------------------------------------------------------


def columns(flow):
    flow = Flow.all_objects.get(pk=flow.pk)
    return (
        flow.trigger_kind,
        flow.trigger_event,
        flow.trigger_subject,
        flow.trigger_condition,
        flow.next_run_at,
    )


CLEARED = ("", "", "", "", None)


def test_approval_sets_the_columns_and_retire_clears_them(owner, workspace):
    watched = create(owner, workspace, {"kind": "manual"}, name="W")
    flow = approved(
        owner, workspace, event(RUN_FINISHED, subject=str(watched.pk), condition="status=failed")
    )
    assert columns(flow) == ("event", RUN_FINISHED, str(watched.pk), "status=failed", None)
    services.retire_version(flow.versions.get(), actor=owner, channel=CHANNEL_WEB)
    assert columns(flow) == CLEARED


def test_disable_trash_restore_and_re_enable(owner, workspace):
    flow = approved(owner, workspace, event(NODES))
    services.update_flow(flow, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    assert columns(flow) == CLEARED
    services.update_flow(flow, actor=owner, channel=CHANNEL_WEB, fields={"enabled": True})
    assert columns(flow)[:2] == ("event", NODES)
    services.trash_flow(flow, actor=owner, channel=CHANNEL_WEB)
    assert columns(flow) == CLEARED
    restored = services.restore_flow(flow.pk, actor=owner, channel=CHANNEL_WEB)
    assert columns(restored) == CLEARED
    services.update_flow(restored, actor=owner, channel=CHANNEL_WEB, fields={"enabled": True})
    assert columns(restored)[:2] == ("event", NODES)


def test_a_schedule_gets_its_kind_and_next_run(owner, workspace):
    before = timezone.now()
    flow = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30})
    kind, _, _, _, next_run_at = columns(flow)
    assert kind == "schedule"
    assert next_run_at > before


def test_the_schedule_claim_never_takes_an_event_flow(owner, workspace):
    flow = approved(owner, workspace, event(NODES))
    assert services.run_due_schedules(now=timezone.now() + timedelta(days=2)) == 0
    assert not FlowRun.objects.filter(flow=flow).exists()


def test_the_data_migration_fills_the_columns(owner, workspace):
    import importlib

    from django.apps import apps

    flow = approved(owner, workspace, event(NODES, condition=""))
    sched = approved(owner, workspace, {"kind": "schedule", "every_minutes": 30}, name="S")
    Flow.objects.filter(pk__in=[flow.pk, sched.pk]).update(trigger_kind="", trigger_event="")
    migration = importlib.import_module("flows.migrations.0007_fill_trigger_columns")
    migration.fill(apps, None)
    assert columns(flow)[:2] == ("event", NODES)
    assert columns(sched)[0] == "schedule"


# --- the subscriber ---------------------------------------------------------------


def make_event(workspace, kind=NODES, subject=None, attrs=None, context=None):
    return events.build_event(
        kind,
        workspace_id=workspace.pk,
        subject=subject or uuid.uuid4(),
        attrs=attrs or {},
        context=context,
    )


def test_the_subscriber_runs_one_select_and_one_insert(owner, workspace, django_assert_num_queries):
    approved(owner, workspace, event(NODES), name="A")
    approved(owner, workspace, event(NODES), name="B")
    item = make_event(workspace, context={"flows_depth": "1"})
    with django_assert_num_queries(2):
        assert triggers.on_event(item) == 2
    rows = FlowTriggerQueue.objects.filter(workspace=workspace)
    assert {r.depth for r in rows} == {2}
    assert {r.source_key for r in rows} == {f"event:{item.id}"}
    row = rows.first()
    assert row.input == {
        "event": {
            "kind": NODES,
            "subject": item.subject,
            "attrs": {},
            "occurred_at": item.occurred_at.isoformat(),
            "depth": 2,
        }
    }


def test_matching_by_workspace_subject_and_condition(owner, workspace, firm):
    node = str(uuid.uuid4())
    any_node = approved(owner, workspace, event(NODES), name="A")
    approved(owner, firm, event(NODES), name="Firm")
    approved(owner, workspace, event("tasks.completed"), name="T")
    rejected = approved(owner, workspace, event(DECIDED, condition="decision=rejected"), name="R")
    approved(owner, workspace, event(DECIDED, condition="decision=approved"), name="P")
    assert triggers.on_event(make_event(workspace, subject=node)) == 1
    assert FlowTriggerQueue.objects.get().flow_id == any_node.pk
    card = str(uuid.uuid4())
    triggers.on_event(make_event(workspace, DECIDED, card, {"decision": "rejected"}))
    assert FlowTriggerQueue.objects.filter(flow=rejected).count() == 1
    assert FlowTriggerQueue.objects.count() == 2


def test_a_specific_subject_matches_only_itself(owner, workspace):
    watched = create(owner, workspace, {"kind": "manual"}, name="W")
    approved(owner, workspace, event(RUN_FINISHED, subject=str(watched.pk)))
    other = create(owner, workspace, {"kind": "manual"}, name="O")
    services.request_run(other, actor=owner, channel=CHANNEL_WEB)
    assert not FlowTriggerQueue.objects.exists()
    services.request_run(watched, actor=owner, channel=CHANNEL_WEB)
    assert FlowTriggerQueue.objects.count() == 1


def test_a_redelivered_event_inserts_nothing_twice(owner, workspace):
    approved(owner, workspace, event(NODES))
    item = make_event(workspace)
    assert triggers.on_event(item) == 1
    triggers.on_event(item)
    assert FlowTriggerQueue.objects.count() == 1


def test_fan_out_and_queue_caps(owner, workspace, settings):
    for index in range(4):
        approved(owner, workspace, event(NODES), name=f"F{index}")
    settings.FLOWS_EVENT_FANOUT_MAX = 3
    triggers.on_event(make_event(workspace))
    assert FlowTriggerQueue.objects.count() == 3
    settings.FLOWS_TRIGGER_QUEUE_MAX = 4
    triggers.on_event(make_event(workspace))
    assert FlowTriggerQueue.objects.count() == 4
    triggers.on_event(make_event(workspace))
    assert FlowTriggerQueue.objects.count() == 4
    drops = AuditLog.objects.filter(action="flow.trigger_dropped")
    assert {d.metadata["reason"] for d in drops} == {"queue_full", "fanout"}
    # Phase 20 branch 3: the fan-out cut is never silent, and audited once
    # per workspace, kind and hour (three cut events, one row).
    assert drops.filter(metadata__reason="fanout").count() == 1


def test_the_subscriber_takes_the_depth_from_the_event_and_drops_past_three(owner, workspace):
    flow = approved(owner, workspace, event(NODES))
    assert triggers.on_event(make_event(workspace, context={"flows_depth": "3"})) == 0
    triggers.on_event(make_event(workspace, context={"flows_depth": "3"}))
    assert not FlowTriggerQueue.objects.exists()
    drops = AuditLog.objects.filter(action="flow.trigger_dropped")
    assert drops.count() == 1
    assert drops.get().metadata == {
        "flow": str(flow.pk),
        "kind": NODES,
        "reason": "depth",
        "depth": 4,
    }


def test_dispatch_only_after_commit(owner, workspace, django_capture_on_commit_callbacks):
    approved(owner, workspace, event(NODES))
    with django_capture_on_commit_callbacks(execute=True):
        try:
            with transaction.atomic():
                emit(NODES, workspace)
                raise RuntimeError("rollback")
        except RuntimeError:
            pass
    assert not FlowTriggerQueue.objects.exists()
    with django_capture_on_commit_callbacks(execute=True):
        emit(NODES, workspace)
    assert FlowTriggerQueue.objects.get().depth == 0


def test_the_subscriber_inside_a_flow_run_context_touches_no_guarded_service(owner, workspace):
    approved(owner, workspace, event(NODES))
    recorder = DenialRecorder(workspace=workspace, source="flows.run")
    with unattended_run(
        "flowrun:test",
        allowed_purposes=frozenset(),
        on_denied=recorder,
        allowed_effects=frozenset(),
    ):
        completed = events.dispatch(make_event(workspace))
    assert completed == len(events.subscribers(NODES))
    assert FlowTriggerQueue.objects.count() == 1
    assert recorder.pending == 0


# --- depth captured at emit time -------------------------------------------------


def test_an_in_run_emit_keeps_its_depth_after_the_reset(
    owner, workspace, django_capture_on_commit_callbacks
):
    approved(owner, workspace, event(NODES))
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            token = triggers.current_run_depth.set(2)
            try:
                emit(NODES, workspace)
            finally:
                # The run's `finally` resets before the outer commit.
                triggers.current_run_depth.reset(token)
            assert triggers.current_run_depth.get() is None
    assert FlowTriggerQueue.objects.get().depth == 3


def test_the_engine_sets_the_depth_while_a_run_executes(owner, workspace, fake_reads):
    seen = []
    fake = fake_reads("probe_read")
    fake.on_call = lambda: seen.append(triggers.current_run_depth.get())
    flow = create(
        owner, workspace, {"kind": "manual"}, {"id": "r", "kind": "read", "tool": "probe_read"}
    )
    services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    assert seen == [0]
    assert triggers.current_run_depth.get() is None


def test_an_in_run_revoke_carries_the_run_depth(owner, workspace, gated_tool):
    """The in-run emit today: a run cancelled while it makes its card
    revokes it (`actor=None`) and `approvals.decided` expired is emitted with
    the run's depth in its context."""
    gated_tool("fake_send")
    captured = []
    real = events.capture_context

    def spy():
        value = real()
        captured.append(value)
        return value

    flow = create(owner, workspace, {"kind": "manual"}, CARD)
    run = FlowRun.objects.create(
        workspace=workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        trigger_depth=2,
    )
    original = FlowRun.objects.filter

    def cancel_first(*args, **kwargs):
        qs = original(*args, **kwargs)
        if kwargs.get("status") == FlowRun.Status.RUNNING and kwargs.get("pk") == run.pk:
            original(pk=run.pk).update(status=FlowRun.Status.CANCELLED)
        return qs

    from unittest import mock

    with (
        mock.patch.object(events, "capture_context", spy),
        mock.patch.object(FlowRun.objects, "filter", side_effect=cancel_first),
    ):
        from flows import engine

        engine.execute(run)
    assert {"flows_depth": "2"} in captured
    step = FlowStepRun.objects.get(run=run, step_id="card")
    card = ApprovalRequest.objects.get(pk=step.request_id)
    assert card.status == ApprovalRequest.Status.EXPIRED


# --- in-process flows.run_finished ----------------------------------------------


def test_a_flow_never_matches_its_own_runs(owner, workspace):
    watcher = approved(owner, workspace, event(RUN_FINISHED))
    services.request_run(watcher, actor=owner, channel=CHANNEL_WEB)
    assert not FlowTriggerQueue.objects.exists()
    other = create(owner, workspace, {"kind": "manual"}, name="O")
    services.request_run(other, actor=owner, channel=CHANNEL_WEB)
    row = FlowTriggerQueue.objects.get()
    assert row.flow_id == watcher.pk
    assert row.depth == 1
    assert row.input["event"]["attrs"] == {"status": "succeeded"}


def test_a_rolled_back_terminal_write_enqueues_nothing(owner, workspace):
    approved(owner, workspace, event(RUN_FINISHED))
    other = create(owner, workspace, {"kind": "manual"}, name="O")
    run = FlowRun.objects.create(
        workspace=workspace,
        flow=other,
        version=other.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
    )
    try:
        with transaction.atomic():
            FlowRun.objects.filter(pk=run.pk).update(status=FlowRun.Status.FAILED)
            triggers.run_terminal(run.pk, FlowRun.Status.FAILED)
            assert FlowTriggerQueue.objects.count() == 1
            raise RuntimeError("rollback")
    except RuntimeError:
        pass
    assert not FlowTriggerQueue.objects.exists()


def test_a_re_run_terminal_path_inserts_no_duplicate(owner, workspace):
    approved(owner, workspace, event(RUN_FINISHED))
    other = create(owner, workspace, {"kind": "manual"}, name="O")
    run = services.request_run(other, actor=owner, channel=CHANNEL_WEB)
    triggers.enqueue_for_terminal(run.pk, FlowRun.Status.SUCCEEDED)
    assert FlowTriggerQueue.objects.count() == 1


def test_a_chain_stops_at_depth_three(owner, workspace):
    root = create(owner, workspace, {"kind": "manual"}, name="F0")
    links = []
    previous = root
    for index in range(1, 5):
        previous = approved(
            owner, workspace, event(RUN_FINISHED, subject=str(previous.pk)), name=f"F{index}"
        )
        links.append(previous)
    services.request_run(root, actor=owner, channel=CHANNEL_WEB)
    assert triggers.drain() == 3
    depths = {
        run.flow_id: run.trigger_depth for run in FlowRun.objects.filter(trigger_kind="event")
    }
    assert depths == {links[0].pk: 1, links[1].pk: 2, links[2].pk: 3}
    assert not FlowRun.objects.filter(flow=links[3]).exists()
    drops = AuditLog.objects.filter(action="flow.trigger_dropped")
    assert [(d.metadata["flow"], d.metadata["reason"]) for d in drops] == [
        (str(links[3].pk), "depth")
    ]
    requested = AuditLog.objects.filter(action="flow.run_requested", metadata__trigger="event")
    assert sorted(r.metadata["depth"] for r in requested) == [1, 2, 3]


# --- the drain ----------------------------------------------------------------------


def test_the_drain_starts_an_approved_version_with_the_event_input(
    owner, workspace, django_capture_on_commit_callbacks
):
    flow = approved(owner, workspace, event(NODES))
    with django_capture_on_commit_callbacks(execute=True):
        emit(NODES, workspace)
    assert triggers.drain() == 1
    run = FlowRun.objects.get(flow=flow)
    assert (run.trigger_kind, run.status, run.messages) == ("event", "succeeded", [NODES])
    row = FlowTriggerQueue.objects.get()
    assert (row.status, row.run_id) == ("started", run.pk)
    assert triggers.drain() == 0


def insert_row(flow, *, kind=NODES, subject=None, attrs=None, depth=0):
    return FlowTriggerQueue.objects.create(
        workspace=flow.workspace,
        flow=flow,
        source_key=f"event:{uuid.uuid4().hex}",
        input=triggers._event_input(
            kind, subject or str(uuid.uuid4()), attrs or {}, timezone.now(), depth
        ),
        depth=depth,
    )


def dropped(code):
    return [
        d.metadata["reason"] for d in AuditLog.objects.filter(action="flow.trigger_dropped")
    ].count(code)


def test_drop_codes_at_drain(owner, workspace):
    off = approved(owner, workspace, event(NODES), name="Off")
    insert_row(off)
    Flow.objects.filter(pk=off.pk).update(enabled=False)
    retired = approved(owner, workspace, event(NODES), name="Retired")
    insert_row(retired)
    services.retire_version(retired.versions.get(), actor=owner, channel=CHANNEL_WEB)
    changed = approved(owner, workspace, event(NODES), name="Changed")
    insert_row(changed)
    services.create_version(
        changed, actor=owner, channel=CHANNEL_WEB, definition=definition(event("tasks.completed"))
    )
    approve(owner, changed)
    assert triggers.drain() == 0
    codes = dict(FlowTriggerQueue.objects.values_list("flow_id", "drop_code"))
    assert codes == {
        off.pk: "flow_disabled",
        retired.pk: "not_approved",
        changed.pk: "trigger_changed",
    }
    assert not FlowRun.objects.exists()
    assert dropped("flow_disabled") == dropped("not_approved") == dropped("trigger_changed") == 1


def test_an_expired_row_for_the_flows_own_card_is_dropped(owner, workspace):
    flow = approved(owner, workspace, event(DECIDED, condition="decision=expired"))
    card = uuid.uuid4()
    run = FlowRun.objects.create(
        workspace=workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
    )
    FlowStepRun.objects.create(
        run=run,
        step_id="c",
        path="c",
        kind="approval",
        position=0,
        status="succeeded",
        request_id=card,
    )
    insert_row(flow, kind=DECIDED, subject=str(card), attrs={"decision": "expired"})
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get().drop_code == "self_card"
    assert dropped("self_card") == 1


def test_an_expiry_watcher_without_a_card_fires_on_another_flows_card(
    owner, workspace, gated_tool, django_capture_on_commit_callbacks
):
    gated_tool("fake_send")
    watcher = approved(owner, workspace, event(DECIDED, condition="decision=expired"), name="W")
    maker = create(owner, workspace, {"kind": "manual"}, CARD, name="M")
    run = services.request_run(maker, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    with django_capture_on_commit_callbacks(execute=True):
        _expire_one(run.waiting_request_id)
    assert triggers.drain() == 1
    assert FlowRun.objects.get(flow=watcher).trigger_kind == "event"


def test_a_card_flow_whose_own_card_expires_in_the_sweep_does_not_loop(
    owner, workspace, gated_tool, django_capture_on_commit_callbacks
):
    gated_tool("fake_send")
    flow = approved(owner, workspace, event(DECIDED, condition="decision=rejected"), CARD)
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.status == FlowRun.Status.WAITING
    with django_capture_on_commit_callbacks(execute=True):
        _expire_one(run.waiting_request_id)
    assert not FlowTriggerQueue.objects.exists()
    assert triggers.drain() == 0
    assert FlowRun.objects.filter(flow=flow).count() == 1


def test_the_hourly_and_daily_caps_hold_for_a_flapping_node(owner, workspace, settings):
    settings.FLOWS_EVENT_RUNS_PER_HOUR = 3
    settings.FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW = 4
    flow = approved(owner, workspace, event(NODES))
    for _ in range(5):
        triggers.on_event(make_event(workspace))
    assert triggers.drain() == 3
    codes = FlowTriggerQueue.objects.filter(status="dropped").values_list("drop_code", flat=True)
    assert list(codes) == ["throttled", "throttled"]
    # Phase 20 branch 3: a cap drop is audited once per flow, code and hour
    # (a flapping source must not write an audit row per drop).
    assert dropped("throttled") == 1
    FlowRun.objects.filter(flow=flow).update(created_at=timezone.now() - timedelta(hours=2))
    for _ in range(3):
        triggers.on_event(make_event(workspace))
    assert triggers.drain() == 1
    assert list(codes.filter(drop_code="daily_cap")) == ["daily_cap", "daily_cap"]
    assert dropped("daily_cap") == 1
    assert FlowRun.objects.filter(flow=flow).count() == 4


def test_the_workspace_daily_cap_drops_throttled(owner, workspace, settings):
    approved(owner, workspace, event(NODES))
    settings.FLOWS_RUNS_PER_DAY = 0
    triggers.on_event(make_event(workspace))
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get().drop_code == "throttled"


def test_the_drain_never_runs_inside_an_unattended_context(owner, workspace):
    approved(owner, workspace, event(NODES))
    triggers.on_event(make_event(workspace))
    with pytest.raises(UnattendedDenied):
        with unattended_run(
            "flowrun:test",
            allowed_purposes=frozenset(),
            on_denied=lambda denial: None,
            allowed_effects=frozenset(),
        ):
            triggers.drain()
    assert FlowTriggerQueue.objects.get().status == "pending"
    assert not FlowRun.objects.exists()


def test_the_tick_drains_and_prune_drops_old_processed_rows(owner, workspace):
    from flows.tasks import prune, tick

    approved(owner, workspace, event(NODES))
    triggers.on_event(make_event(workspace))
    assert tick() == 1
    FlowTriggerQueue.objects.update(updated_at=timezone.now() - timedelta(days=8))
    triggers.on_event(make_event(workspace))
    prune()
    assert list(FlowTriggerQueue.objects.values_list("status", flat=True)) == ["pending"]


# --- the one writer (structural) -------------------------------------------------

MATCH_COLUMNS = {
    "trigger_kind",
    "trigger_event",
    "trigger_subject",
    "trigger_condition",
    "next_run_at",
}
WRITE_METHODS = {"update", "create", "bulk_create", "get_or_create", "update_or_create", "save"}
# (module, function) allowed to write a match column of `Flow`.
ALLOWED_WRITERS = {
    ("flows/triggers.py", "sync_trigger"),
    # The schedule claim advances `next_run_at` of schedule rows only.
    ("flows/services.py", "run_due_schedules"),
    # Phase 20 D5: the poll claim advances `next_run_at` of poll rows only.
    ("flows/polling.py", "run_due_polls"),
    ("flows/migrations/0007_fill_trigger_columns.py", "fill"),
    # `FlowRun.trigger_kind` (another model's column of the same name).
    ("flows/services.py", "request_run"),
    ("flows/services.py", "start_unattended_run"),
    # Phase 21 D5: a subflow child's `FlowRun.trigger_kind` (same reason).
    ("flows/subflows.py", "start_child"),
}


def _writes(func):
    """The match-column names a function writes: a write call's keywords,
    an attribute assignment, or `update_fields=[...]`."""
    import ast

    written = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            method = getattr(node.func, "attr", getattr(node.func, "id", ""))
            for keyword in node.keywords:
                if keyword.arg == "update_fields" and isinstance(
                    keyword.value, ast.List | ast.Tuple
                ):
                    written |= {e.value for e in keyword.value.elts if isinstance(e, ast.Constant)}
                elif keyword.arg and (method in WRITE_METHODS or method == "Flow"):
                    written.add(keyword.arg)
        elif isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            written |= {t.attr for t in targets if isinstance(t, ast.Attribute)}
    return written & MATCH_COLUMNS


def test_only_sync_trigger_writes_the_match_columns():
    """D3: `sync_trigger` is the one writer of `Flow`'s match columns and
    `next_run_at`; the schedule claim only advances `next_run_at` of its
    own kind. Any other assignment, write keyword or `update_fields` entry
    naming one, in an app that may import `flows` (import-linter: only
    `assistant`, `hud` and `ops` besides `flows` itself), fails here.
    `sync_trigger` writes through `update(**columns)`, which this scan does
    not see; it is allowlisted by name."""
    import ast
    from pathlib import Path

    backend = Path(__file__).resolve().parents[2]
    found = set()
    for app in ("flows", "assistant", "hud", "ops"):
        for path in (backend / app).rglob("*.py"):
            rel = path.relative_to(backend).as_posix()
            if "/tests/" in rel:
                continue
            tree = ast.parse(path.read_text())
            for func in ast.walk(tree):
                if isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef) and _writes(func):
                    found.add((rel, func.name))
    assert found <= ALLOWED_WRITERS, sorted(found - ALLOWED_WRITERS)
    # The scan sees the claim's write (it is not blind).
    assert ("flows/services.py", "run_due_schedules") in found


# --- skip_locked with two connections ----------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_drains_on_two_connections_start_each_row_once(owner, workspace, monkeypatch):
    import threading

    from django.db import connections

    if connection.vendor != "postgresql":
        pytest.skip("skip_locked needs PostgreSQL")
    monkeypatch.setattr(services, "_dispatch", lambda run_id: None)
    approved(owner, workspace, event(NODES))
    first = insert_row(Flow.objects.get(workspace=workspace))
    insert_row(Flow.objects.get(workspace=workspace))
    locked, release = threading.Event(), threading.Event()

    def hold_first_row():
        try:
            with transaction.atomic():
                FlowTriggerQueue.objects.select_for_update().filter(pk=first.pk).first()
                locked.set()
                release.wait(10)
        finally:
            connections.close_all()

    holder = threading.Thread(target=hold_first_row)
    holder.start()
    assert locked.wait(10)
    try:
        assert triggers.drain() == 1
        assert FlowTriggerQueue.objects.get(pk=first.pk).status == "pending"
    finally:
        release.set()
        holder.join(10)

    results = []
    barrier = threading.Barrier(2)

    def drain_in_thread():
        try:
            barrier.wait(10)
            results.append(triggers.drain())
        finally:
            connections.close_all()

    threads = [threading.Thread(target=drain_in_thread) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(results) == [0, 1]
    assert FlowRun.objects.count() == 2
    assert set(FlowTriggerQueue.objects.values_list("status", flat=True)) == {"started"}
    assert FlowTriggerQueue.objects.exclude(run=None).values("run").distinct().count() == 2


# --- the editor's listing --------------------------------------------------------


def test_event_kinds_lists_kinds_conditions_and_subjects(owner, workspace, firm, web_client):
    flow = create(owner, workspace, {"kind": "manual"}, name="İzlenen")
    create(owner, firm, {"kind": "manual"}, name="Firm")
    response = web_client(owner).get(f"/api/v1/flows/event-kinds?workspace={workspace.pk}")
    assert response.status_code == 200
    kinds = {k["name"]: k for k in response.json()["kinds"]}
    assert set(kinds) == set(triggers.TRIGGER_EVENT_KINDS)
    assert kinds[DECIDED]["loop_shape_conditions"] == ["decision=approved", "decision=rejected"]
    assert "decision=expired" in kinds[DECIDED]["conditions"]
    assert kinds[RUN_FINISHED]["subjects"] == [{"id": str(flow.pk), "label": "İzlenen"}]


def test_event_kinds_of_another_users_workspace_is_404(owner, member, web_client):
    foreign = Workspace.objects.get(owner=member)
    response = web_client(owner).get(f"/api/v1/flows/event-kinds?workspace={foreign.pk}")
    assert response.status_code == 404

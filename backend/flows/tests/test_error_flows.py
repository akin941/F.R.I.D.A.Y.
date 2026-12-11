"""Phase 20 D4 (ADR-024 decision 4): error flows and the notices bridge --
the `error` trigger, `Flow.error_flow` (owner, web, same workspace), firing
only on an unattended non-error run's failure, the failure input (ids,
names, closed codes; never outputs, input or messages), the drain
(`not_error_flow`, exempt from the depth cap), the `flows.notified` probe
(flow name and link, never the notify text). Also branch 2's reviewer
minors in `flows.triggers`: the drain survives an unexpected exception
(`internal`), maps `depth`, and `enqueue_for_terminal` never cuts its
fan-out silently. The heartbeat notice and preflight `flows_error_flows`
are in `ops/tests/test_flows_error_flows.py` (`flows` may not import
`proactive` or `ops`)."""

import json
import uuid
from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone

from audit.models import AuditLog
from core import probes
from core.channels import CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from flows import services, triggers
from flows.event_kinds import RUN_FINISHED
from flows.models import Flow, FlowRun, FlowTriggerQueue
from flows.probes import SPEC
from tools import registry
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

ERROR = {"kind": "error"}
WEBHOOK = {"kind": "webhook"}
NOTE = {
    "id": "n",
    "kind": "notify",
    "text": "{{ input.failed.flow_name }}/{{ input.failed.error_code }}",
}


def definition(trigger, *steps):
    return {"schema": 1, "trigger": dict(trigger), "steps": list(steps or (NOTE,))}


def create(owner, workspace, trigger, *steps, name="F"):
    return services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name=name,
        definition=definition(trigger, *steps),
    )


def approve(owner, flow):
    version = flow.versions.order_by("-number").first()
    preview = services.preview_version(version, actor=owner)
    assert preview["approvable"], preview["problems"]
    services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=version.sha256,
        allowlist_hash=preview["allowlist_hash"],
    )
    flow.refresh_from_db()
    return flow


def approved(owner, workspace, trigger, *steps, name="F"):
    return approve(owner, create(owner, workspace, trigger, *steps, name=name))


def set_error_flow(owner, flow, target):
    services.update_flow(
        flow,
        actor=owner,
        channel=CHANNEL_WEB,
        fields={"error_flow": None if target is None else str(target.pk)},
    )
    flow.refresh_from_db()
    return flow


def finished_run(owner, flow, *, trigger_kind="schedule", status="failed", depth=0, code="x"):
    """A run of `flow` made terminal by a write that calls `run_terminal`,
    as every terminal site does."""
    run = FlowRun.objects.create(
        workspace=flow.workspace,
        flow=flow,
        version=flow.versions.order_by("-number").first(),
        trigger_kind=trigger_kind,
        requested_by=owner,
        trigger_depth=depth,
    )
    with transaction.atomic():
        FlowRun.objects.filter(pk=run.pk).update(
            status=status, error_code=code if status == "failed" else "", finished_at=timezone.now()
        )
        triggers.run_terminal(run.pk, status)
    return run


def dropped(code):
    return AuditLog.objects.filter(action="flow.trigger_dropped", metadata__reason=code).count()


@pytest.fixture
def pair(owner, workspace):
    """An approved error flow `handler` and a webhook flow `source` that
    names it."""
    handler = approved(owner, workspace, ERROR, name="Hata işleyici")
    source = approved(owner, workspace, WEBHOOK, name="Kaynak")
    return set_error_flow(owner, source, handler), handler


# --- schema and match columns ---------------------------------------------------


def test_the_error_trigger_takes_no_other_key(owner, workspace):
    flow = approved(owner, workspace, ERROR)
    flow = Flow.objects.get(pk=flow.pk)
    assert (flow.trigger_kind, flow.trigger_event, flow.next_run_at) == ("error", "", None)
    with pytest.raises(services.FlowsError) as exc:
        create(owner, workspace, {"kind": "error", "event": RUN_FINISHED})
    assert {code for _, code in exc.value.problems} == {"unknown_keys"}


def test_an_error_flow_never_starts_by_itself(owner, workspace):
    flow = approved(owner, workspace, ERROR)
    for kind in ("schedule", "webhook", "event"):
        with pytest.raises(services.FlowsError) as exc:
            services.start_unattended_run(flow, trigger_kind=kind)
        assert exc.value.code == "trigger_changed"
    assert not FlowRun.objects.exists()


# --- the owner setting ------------------------------------------------------------


def test_the_owner_sets_and_clears_the_error_flow_over_the_web(owner, workspace, web_client):
    handler = create(owner, workspace, ERROR, name="H")
    source = approved(owner, workspace, WEBHOOK, name="S")
    client = web_client(owner)
    response = client.patch(
        f"/api/v1/flows/{source.pk}", {"error_flow": str(handler.pk)}, format="json"
    )
    assert response.status_code == 200, response.content
    body = response.json()
    # Named before its `error` version is approved: allowed, with a warning.
    assert (body["error_flow"], body["error_flow_warning"]) == (str(handler.pk), "not_error_flow")
    audit = AuditLog.objects.filter(action="flow.updated").latest("created_at")
    assert audit.metadata["fields"] == ["error_flow"]
    assert str(handler.pk) not in json.dumps(audit.metadata)
    approve(owner, handler)
    assert client.get(f"/api/v1/flows/{source.pk}").json()["error_flow_warning"] == ""
    services.update_flow(handler, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    assert client.get(f"/api/v1/flows/{source.pk}").json()["error_flow_warning"] == (
        "error_flow_disabled"
    )
    response = client.patch(f"/api/v1/flows/{source.pk}", {"error_flow": None}, format="json")
    assert response.json()["error_flow"] is None
    assert Flow.objects.get(pk=source.pk).error_flow_id is None


def test_a_bad_error_flow_is_refused(owner, workspace, firm, member, web_client):
    source = create(owner, workspace, WEBHOOK, name="S")
    firm_flow = create(owner, firm, ERROR, name="Firm")
    trashed = create(owner, workspace, ERROR, name="T")
    services.trash_flow(trashed, actor=owner, channel=CHANNEL_WEB)
    foreign_ws = Workspace.objects.get(owner=member)
    foreign = Flow.objects.create(workspace=foreign_ws, name="X", created_by=member)
    client = web_client(owner)
    for value in (
        str(source.pk),  # itself
        str(firm_flow.pk),  # another workspace of the same owner
        str(foreign.pk),  # another user's workspace (forged id)
        str(trashed.pk),
        str(uuid.uuid4()),
        "not-a-uuid",
        42,
    ):
        response = client.patch(f"/api/v1/flows/{source.pk}", {"error_flow": value}, format="json")
        assert response.status_code == 400, value
        assert response.json()["code"] == "error_flow_invalid"
    assert Flow.objects.get(pk=source.pk).error_flow_id is None
    assert not AuditLog.objects.filter(action="flow.updated").exists()


# --- firing -------------------------------------------------------------------------


def test_an_unattended_failure_runs_the_error_flow_with_ids_and_codes_only(
    owner, workspace, fake_reads
):
    ok = fake_reads("fake_ok")
    ok.result = registry.ReadResult(text="OUTPUT-TEXT", structured={"v": "OUTPUT-TEXT"})
    bad = fake_reads("fake_bad")
    bad.error = RuntimeError("ERROR-DETAIL")
    handler = approved(owner, workspace, ERROR, name="Hata işleyici")
    source = approved(
        owner,
        workspace,
        WEBHOOK,
        {"id": "say", "kind": "notify", "text": "MESSAGE-TEXT"},
        {"id": "good", "kind": "read", "tool": "fake_ok", "args": {"r": "x"}},
        {"id": "boom", "kind": "read", "tool": "fake_bad", "args": {"r": "x"}},
        name="Kaynak",
    )
    set_error_flow(owner, source, handler)
    run = services.start_unattended_run(
        source, trigger_kind="webhook", run_input={"x": "INPUT-TEXT"}
    )
    run.refresh_from_db()
    assert (run.status, run.error_code, run.messages) == ("failed", "read_failed", ["MESSAGE-TEXT"])
    row = FlowTriggerQueue.objects.get()
    assert (row.kind, row.flow_id, row.depth, row.source_key) == (
        "error",
        handler.pk,
        1,
        f"error:{run.pk}",
    )
    assert row.input == {
        "failed": {
            "flow_id": str(source.pk),
            "flow_name": "Kaynak",
            "run_id": str(run.pk),
            "trigger": "webhook",
            "error_code": "read_failed",
            "step_id": "boom",
            "subflow_error_code": "",
            "finished_at": run.finished_at.isoformat(),
        }
    }
    text = json.dumps(row.input)
    for leaked in ("OUTPUT-TEXT", "INPUT-TEXT", "MESSAGE-TEXT", "ERROR-DETAIL"):
        assert leaked not in text
    assert triggers.drain() == 1
    error_run = FlowRun.objects.get(flow=handler)
    assert (error_run.trigger_kind, error_run.status, error_run.trigger_depth) == (
        "error",
        "succeeded",
        1,
    )
    assert error_run.messages == ["Kaynak/read_failed"]
    assert error_run.input == row.input
    requested = AuditLog.objects.get(action="flow.run_requested", metadata__trigger="error")
    assert requested.metadata["depth"] == 1 and requested.actor is None


@pytest.mark.parametrize("trigger_kind", ["schedule", "webhook", "event"])
def test_every_unattended_trigger_fires_on_failure(owner, pair, trigger_kind):
    source, handler = pair
    finished_run(owner, source, trigger_kind=trigger_kind)
    assert FlowTriggerQueue.objects.get().flow_id == handler.pk


@pytest.mark.parametrize(
    ("trigger_kind", "status"),
    [
        ("manual", "failed"),  # the owner is watching
        ("error", "failed"),  # an error run's failure never fires (no recursion)
        ("schedule", "cancelled"),
        ("schedule", "succeeded"),
    ],
)
def test_nothing_else_fires_the_error_flow(owner, pair, trigger_kind, status):
    source, _ = pair
    finished_run(owner, source, trigger_kind=trigger_kind, status=status)
    assert not FlowTriggerQueue.objects.exists()


def test_a_failing_error_flow_does_not_fire_its_own_error_flow(owner, workspace, fake_reads):
    bad = fake_reads("fake_bad")
    bad.error = RuntimeError("x")
    last = approved(owner, workspace, ERROR, name="Son")
    handler = approved(
        owner,
        workspace,
        ERROR,
        {"id": "boom", "kind": "read", "tool": "fake_bad", "args": {"r": "x"}},
        name="Bozuk işleyici",
    )
    set_error_flow(owner, handler, last)
    source = approved(
        owner,
        workspace,
        WEBHOOK,
        NOTE,
        {"id": "b", "kind": "read", "tool": "fake_bad", "args": {"r": "x"}},
        name="S",
    )
    set_error_flow(owner, source, handler)
    services.start_unattended_run(source, trigger_kind="webhook")
    assert triggers.drain() == 1
    assert FlowRun.objects.get(flow=handler).status == "failed"
    assert triggers.drain() == 0
    assert not FlowRun.objects.filter(flow=last).exists()
    assert FlowTriggerQueue.objects.count() == 1


def test_a_target_without_the_error_trigger_drops_not_error_flow(owner, workspace):
    target = approved(owner, workspace, WEBHOOK, name="Webhook")
    source = approved(owner, workspace, WEBHOOK, name="S")
    set_error_flow(owner, source, target)
    finished_run(owner, source, trigger_kind="webhook")
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get().drop_code == "not_error_flow"
    assert dropped("not_error_flow") == 1
    assert not FlowRun.objects.filter(flow=target).exists()


def test_a_disabled_or_trashed_target_drops_flow_disabled(owner, pair):
    source, handler = pair
    services.trash_flow(handler, actor=owner, channel=CHANNEL_WEB)
    finished_run(owner, source)
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get().drop_code == "flow_disabled"


# --- branch 3's reviewer minors (folded into branch 4) ---------------------------


@pytest.mark.parametrize("change", ["cleared", "retargeted"])
def test_an_error_row_is_dropped_when_the_source_no_longer_names_the_target(
    owner, workspace, pair, change
):
    """The drain re-checks the source flow's current `error_flow` (joined
    through the source run): an owner who cleared or changed it after the
    failure was enqueued wins."""
    source, handler = pair
    finished_run(owner, source)
    other = approved(owner, workspace, ERROR, name="Başka işleyici")
    set_error_flow(owner, source, None if change == "cleared" else other)
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get(flow=handler).drop_code == "trigger_changed"
    assert not FlowRun.objects.filter(flow__in=[handler, other]).exists()
    assert dropped("trigger_changed") == 1


def test_an_error_row_whose_source_run_is_gone_is_not_started(owner, pair):
    source, handler = pair
    run = finished_run(owner, source)
    FlowRun.objects.filter(pk=run.pk).delete()
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get(flow=handler).drop_code == "trigger_changed"


@pytest.mark.parametrize("code", ["not_error_flow", "flow_disabled"])
def test_repeated_target_drops_are_audited_once_per_flow_and_hour(owner, workspace, caplog, code):
    target = approved(owner, workspace, ERROR if code == "flow_disabled" else WEBHOOK, name="Hedef")
    source = approved(owner, workspace, WEBHOOK, name="S")
    set_error_flow(owner, source, target)
    if code == "flow_disabled":
        services.update_flow(target, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    for _ in range(3):
        finished_run(owner, source, trigger_kind="webhook")
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.filter(drop_code=code).count() == 3
    assert dropped(code) == 1
    assert caplog.text.count(f"reason={code}") == 2


def test_error_rows_past_depth_three_are_still_delivered(owner, workspace, pair):
    source, handler = pair
    watcher = approved(
        owner,
        workspace,
        {"kind": "event", "event": RUN_FINISHED, "subject": "", "condition": ""},
        name="W",
    )
    finished_run(owner, source, trigger_kind="event", depth=3)
    # The run_finished watcher would be depth 4: not queued; the error row is.
    row = FlowTriggerQueue.objects.get()
    assert (row.kind, row.depth) == ("error", 4)
    assert triggers.drain() == 1
    error_run = FlowRun.objects.get(flow=handler)
    assert (error_run.status, error_run.trigger_depth) == ("succeeded", 4)
    # The error run's own run_finished row (depth 5) is dropped by the cap.
    assert not FlowTriggerQueue.objects.filter(flow=watcher).exists()
    assert dropped("depth") == 1


def test_a_redelivered_terminal_write_enqueues_one_error_row(owner, pair):
    source, _ = pair
    run = finished_run(owner, source)
    triggers.enqueue_for_terminal(run.pk, "failed")
    assert FlowTriggerQueue.objects.filter(kind="error").count() == 1


def test_error_rows_are_capped_per_flow_per_hour(owner, pair, settings):
    settings.FLOWS_EVENT_RUNS_PER_HOUR = 2
    source, handler = pair
    for _ in range(3):
        finished_run(owner, source)
    assert triggers.drain() == 2
    assert FlowTriggerQueue.objects.filter(drop_code="throttled").count() == 1
    assert FlowRun.objects.filter(flow=handler).count() == 2


def test_the_error_queue_cap_holds(owner, pair, settings):
    settings.FLOWS_TRIGGER_QUEUE_MAX = 1
    source, _ = pair
    finished_run(owner, source)
    finished_run(owner, source)
    assert FlowTriggerQueue.objects.count() == 1
    assert dropped("queue_full") == 1


def test_the_drain_never_runs_inside_an_unattended_context(owner, pair):
    source, _ = pair
    finished_run(owner, source)
    with pytest.raises(UnattendedDenied):
        with unattended_run(
            "flowrun:test",
            allowed_purposes=frozenset(),
            on_denied=lambda denial: None,
            allowed_effects=frozenset(),
        ):
            triggers.drain()
    assert FlowTriggerQueue.objects.get().status == "pending"


# --- branch 2 reviewer minors ----------------------------------------------------------


def test_an_unexpected_exception_drops_the_row_internal_and_the_queue_moves_on(
    owner, workspace, pair, monkeypatch, caplog
):
    source, handler = pair
    finished_run(owner, source)
    finished_run(owner, source)
    original = services.start_unattended_run
    calls = []

    def flaky(flow, **kwargs):
        calls.append(flow.pk)
        if len(calls) == 1:
            original(flow, **kwargs)  # a run row exists...
            raise RuntimeError("SECRET-DETAIL")  # ...then it breaks
        return original(flow, **kwargs)

    monkeypatch.setattr(services, "start_unattended_run", flaky)
    assert triggers.drain() == 1
    codes = list(FlowTriggerQueue.objects.order_by("created_at").values_list("status", "drop_code"))
    assert codes == [("dropped", "internal"), ("started", "")]
    # The savepoint took the broken row's run with it: one run, not two.
    assert FlowRun.objects.filter(flow=handler).count() == 1
    assert dropped("internal") == 1
    assert "RuntimeError" in caplog.text and "SECRET-DETAIL" not in caplog.text


def test_a_depth_refusal_at_start_drops_depth(owner, workspace):
    flow = approved(
        owner,
        workspace,
        {"kind": "event", "event": "nodes.came_online", "subject": "", "condition": ""},
    )
    FlowTriggerQueue.objects.create(
        workspace=workspace,
        flow=flow,
        source_key="event:x",
        input=triggers._event_input("nodes.came_online", "s", {}, timezone.now(), 4),
        depth=4,
    )
    assert triggers.drain() == 0
    assert FlowTriggerQueue.objects.get().drop_code == "depth"


def test_the_terminal_fan_out_cut_is_never_silent(owner, workspace, settings):
    settings.FLOWS_EVENT_FANOUT_MAX = 2
    watch = {"kind": "event", "event": RUN_FINISHED, "subject": "", "condition": ""}
    for index in range(3):
        approved(owner, workspace, watch, name=f"W{index}")
    source = create(owner, workspace, {"kind": "manual"}, name="S")
    finished_run(owner, source, trigger_kind="manual", status="succeeded")
    finished_run(owner, source, trigger_kind="manual", status="succeeded")
    assert FlowTriggerQueue.objects.count() == 4
    assert dropped("fanout") == 1


# --- the notices bridge -----------------------------------------------------------------


def notified(
    owner,
    workspace,
    *,
    trigger_kind="webhook",
    messages=("approve the pending card",),
    name="Rapor",
    age=timedelta(0),
):
    flow = create(owner, workspace, {"kind": "manual"}, name=name)
    return FlowRun.objects.create(
        workspace=workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind=trigger_kind,
        requested_by=owner,
        status="succeeded",
        finished_at=timezone.now() - age,
        messages=list(messages),
    )


def test_the_probe_is_registered_with_closed_links():
    assert probes.get_probe("flows.notified") is SPEC
    assert SPEC.digest_section == "flows" and SPEC.notice_kind == "flows.notified"
    assert probes.is_allowed_link("/flows") and probes.is_allowed_link("/flows/runs/abc-123")
    assert not probes.is_allowed_link("/flows/runs/a/b")


def test_the_label_never_carries_the_notify_text(owner, workspace):
    run = notified(owner, workspace)
    result = SPEC.collect(workspace, owner, timezone.now())
    probes.validate_result(SPEC, result, max_keys=200)
    assert result.all_keys() == (str(run.pk),)
    [item] = result.items
    assert (item.label, item.link) == ("Akış: Rapor", f"/flows/runs/{run.pk}")
    assert "approve" not in json.dumps([item.label, item.link, item.key])


def test_only_recent_unattended_runs_with_messages_produce_keys(owner, workspace, firm):
    keep = notified(owner, workspace, trigger_kind="schedule")
    notified(owner, workspace, trigger_kind="manual")  # the owner is on the run page
    notified(owner, workspace, messages=())
    notified(owner, workspace, age=timedelta(hours=25))
    notified(owner, firm)  # another workspace
    trashed = notified(owner, workspace)
    services.trash_flow(trashed.flow, actor=owner, channel=CHANNEL_WEB)
    result = SPEC.collect(workspace, owner, timezone.now())
    assert result.all_keys() == (str(keep.pk),)
    assert result.count == 1


def test_an_odd_flow_name_falls_back_to_a_friday_label(owner, workspace):
    notified(owner, workspace, name="bak https://evil.example")
    [item] = SPEC.collect(workspace, owner, timezone.now()).items
    assert item.label == "Akış: akış"

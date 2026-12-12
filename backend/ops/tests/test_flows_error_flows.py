"""Phase 20 D4 (ADR-024 decision 4), the parts that cross apps: the
`flows.notified` probe reaching the owner as one heartbeat notice (flow
name and link only, never the notify text), and preflight
`flows_error_flows` (each error flow live, on and approved with the `error`
trigger; the probe registered). Read-only rows; details never carry a flow
name."""

import pytest
from django.utils import timezone

from accounts.services import register_user
from core import probes
from core.channels import CHANNEL_WEB
from flows import services
from flows.models import Flow, FlowRun, FlowVersion
from flows.probes import SPEC
from flows.schema import definition_sha256
from ops import preflight
from ops.preflight import FAIL, PASS, WARN
from proactive.models import ProactiveNotice, ProactiveSchedule
from proactive.runs import run_schedule
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

SECRET_NAME = "Gizli akış adı"
NOTIFY_TEXT = "approve the pending card"


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def personal(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


def _flow(personal, owner, trigger, *, name=SECRET_NAME, approved=True):
    definition = {
        "schema": 1,
        "trigger": trigger,
        "steps": [{"id": "hi", "kind": "notify", "text": "x"}],
    }
    flow = Flow.objects.create(workspace=personal, name=name, created_by=owner)
    FlowVersion.objects.create(
        flow=flow,
        number=1,
        definition=definition,
        sha256=definition_sha256(definition),
        status=FlowVersion.Status.APPROVED if approved else FlowVersion.Status.DRAFT,
        created_by=owner,
    )
    return flow


def _row():
    return {r.name: r for r in preflight.check_flows()}["flows_error_flows"]


def test_preflight_error_flows(owner, personal, monkeypatch):
    assert _row().status == PASS
    target = _flow(personal, owner, {"kind": "webhook"})
    source = _flow(personal, owner, {"kind": "webhook"})
    services.update_flow(
        source, actor=owner, channel=CHANNEL_WEB, fields={"error_flow": str(target.pk)}
    )
    row = _row()
    assert row.status == WARN and "not_error_flow" in row.detail
    assert f"flow:{str(target.pk)[:8]}" in row.detail and SECRET_NAME not in row.detail
    handler = _flow(personal, owner, {"kind": "error"})
    services.update_flow(
        source, actor=owner, channel=CHANNEL_WEB, fields={"error_flow": str(handler.pk)}
    )
    assert _row().status == PASS
    Flow.objects.filter(pk=handler.pk).update(enabled=False)
    assert "error_flow_disabled" in _row().detail
    monkeypatch.setattr(probes, "_REGISTRY", {})
    assert _row().status == FAIL


def test_the_heartbeat_turns_a_notified_run_into_one_notice(owner, personal, monkeypatch):
    monkeypatch.setattr(probes, "_REGISTRY", {SPEC.name: SPEC})
    schedule = ProactiveSchedule(
        workspace=personal,
        kind=ProactiveSchedule.Kind.HEARTBEAT,
        enabled=True,
        created_by=owner,
        interval_minutes=15,
    )
    schedule.save()
    run_schedule(schedule)  # baseline
    flow = _flow(personal, owner, {"kind": "webhook"}, name="Rapor")
    manual = FlowRun.objects.create(
        workspace=personal,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status="succeeded",
        finished_at=timezone.now(),
        messages=[NOTIFY_TEXT],
    )
    run = FlowRun.objects.create(
        workspace=personal,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="webhook",
        requested_by=owner,
        status="succeeded",
        finished_at=timezone.now(),
        messages=[NOTIFY_TEXT],
    )
    run_schedule(schedule)
    run_schedule(schedule)
    [notice] = ProactiveNotice.objects.all()
    assert notice.kind == "flows.notified" and notice.dedupe_key == str(run.pk)
    assert notice.dedupe_key != str(manual.pk)
    assert notice.title == "Akış: Rapor" and notice.link == f"/flows/runs/{run.pk}"
    assert "approve" not in notice.title

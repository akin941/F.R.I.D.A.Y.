"""`manage.py preflight` flows rows (Phase 14 closeout): the purposes and
prompts, the beat, the credential key, schedules, allowlist drift and the
last day's runs. Read-only: no model call, no run started, nothing
written; details never carry a flow name."""

from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from django.utils import timezone

from accounts.services import register_user
from ai_core.models import ModelUsage
from flows import schedule
from flows.models import Flow, FlowRun, FlowVersion
from flows.schema import definition_sha256
from ops import preflight
from ops.preflight import FAIL, PASS, WARN
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

SECRET_NAME = "Gizli akış adı"


def _rows():
    return {r.name: r for r in preflight.check_flows()}


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def personal(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


def _flow(personal, owner, trigger, *, next_run_at=None, allowlist=None):
    definition = {
        "schema": 1,
        "trigger": trigger,
        "steps": [{"id": "hi", "kind": "notify", "text": "x"}],
    }
    flow = Flow.objects.create(
        workspace=personal,
        name=SECRET_NAME,
        created_by=owner,
        next_run_at=next_run_at,
    )
    FlowVersion.objects.create(
        flow=flow,
        number=1,
        definition=definition,
        sha256=definition_sha256(definition),
        status=FlowVersion.Status.APPROVED,
        created_by=owner,
        effect_allowlist=(
            allowlist
            if allowlist is not None
            else [{"effect": "flow_notify", "subject": "run", "fingerprint": ""}]
        ),
        approved_by=owner,
        approved_at=timezone.now(),
    )
    return flow


def test_a_seeded_install_passes_ai_and_beat():
    rows = _rows()
    assert rows["flows_ai"].status == PASS, rows["flows_ai"].detail
    assert rows["flows_beat"].status == PASS, rows["flows_beat"].detail
    assert set(rows) == {
        "flows_ai",
        "flows_beat",
        "flows_credential_key",
        "flows_schedules",
        "flows_allowlists",
        "flows_triggers",
        "flows_error_flows",
        "flows_recent_runs",
    }


def test_the_credential_key(settings, personal, owner):
    settings.FRIDAY_CREDENTIAL_KEY = ""
    assert _rows()["flows_credential_key"].status == WARN
    settings.FRIDAY_CREDENTIAL_KEY = "not-a-key"
    assert _rows()["flows_credential_key"].status == FAIL
    key = Fernet.generate_key().decode()
    settings.FRIDAY_CREDENTIAL_KEY = key
    flow = _flow(personal, owner, {"kind": "webhook"})
    _, encrypted = schedule.new_secret()
    Flow.objects.filter(pk=flow.pk).update(webhook_secret=encrypted)
    row = _rows()["flows_credential_key"]
    assert row.status == PASS and key not in row.detail
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    row = _rows()["flows_credential_key"]
    assert row.status == FAIL and str(flow.pk)[:8] in row.detail
    settings.FRIDAY_CREDENTIAL_KEY = ""
    assert _rows()["flows_credential_key"].status == FAIL


def test_schedules(personal, owner):
    assert _rows()["flows_schedules"].status == PASS
    now = timezone.now()
    flow = _flow(personal, owner, {"kind": "schedule", "every_minutes": 5}, next_run_at=None)
    row = _rows()["flows_schedules"]
    assert row.status == FAIL and "no next run" in row.detail
    Flow.objects.filter(pk=flow.pk).update(next_run_at=now - timedelta(hours=1))
    row = _rows()["flows_schedules"]
    assert row.status == FAIL and "overdue" in row.detail
    Flow.objects.filter(pk=flow.pk).update(next_run_at=now + timedelta(minutes=5))
    assert _rows()["flows_schedules"].status == PASS
    # A disabled flow is not expected to run.
    Flow.objects.filter(pk=flow.pk).update(enabled=False, next_run_at=None)
    assert _rows()["flows_schedules"].status == PASS


def test_allowlist_drift_warns(personal, owner):
    _flow(personal, owner, {"kind": "manual"})
    assert _rows()["flows_allowlists"].status == PASS
    _flow(personal, owner, {"kind": "manual"}, allowlist=[])
    assert _rows()["flows_allowlists"].status == WARN


def test_recent_runs(personal, owner):
    flow = _flow(personal, owner, {"kind": "manual"})
    version = flow.versions.get()
    assert _rows()["flows_recent_runs"].status == PASS

    def run(**fields):
        return FlowRun.objects.create(
            flow=flow,
            version=version,
            workspace=personal,
            requested_by=owner,
            trigger_kind="manual",
            **fields,
        )

    run(status=FlowRun.Status.SUCCEEDED)
    run(status=FlowRun.Status.FAILED, error_code="read_refused")
    row = _rows()["flows_recent_runs"]
    assert row.status == WARN and "read_refused=1" in row.detail
    old = run(status=FlowRun.Status.RUNNING)
    FlowRun.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=1))
    assert "past the timeout" in _rows()["flows_recent_runs"].detail


def test_read_only_and_no_flow_names(personal, owner):
    _flow(personal, owner, {"kind": "schedule", "every_minutes": 5}, next_run_at=None)
    before = (FlowRun.objects.count(), ModelUsage.objects.count())
    details = " ".join(r.detail for r in preflight.check_flows())
    assert SECRET_NAME not in details
    assert (FlowRun.objects.count(), ModelUsage.objects.count()) == before


# --- Phase 20 D3: flows_triggers ---


def _event(kind, subject=""):
    return {"kind": "event", "event": kind, "subject": subject, "condition": ""}


def test_triggers_pass_without_event_flows_and_with_a_live_subject(personal, owner):
    assert _rows()["flows_triggers"].status == PASS
    watched = _flow(personal, owner, {"kind": "manual"})
    _flow(personal, owner, _event("flows.run_finished", str(watched.pk)))
    row = _rows()["flows_triggers"]
    assert row.status == PASS and "1 event-triggered" in row.detail


def test_an_unregistered_kind_or_a_gone_subject_fails(personal, owner):
    flow = _flow(personal, owner, _event("nodes.gone"))
    row = _rows()["flows_triggers"]
    assert row.status == FAIL and f"{str(flow.pk)[:8]} (unknown_event)" in row.detail
    Flow.objects.filter(pk=flow.pk).update(enabled=False)
    gone = _flow(
        personal, owner, _event("flows.run_finished", "4b0f8a8e-0000-4000-8000-000000000000")
    )
    row = _rows()["flows_triggers"]
    assert row.status == FAIL and f"{str(gone.pk)[:8]} (subject_invalid)" in row.detail


def test_a_stale_queue_and_drops_warn(personal, owner):
    from audit.models import AuditLog
    from flows.models import FlowTriggerQueue

    flow = _flow(personal, owner, _event("nodes.came_online"))
    row = FlowTriggerQueue.objects.create(workspace=personal, flow=flow, source_key="event:x")
    assert _rows()["flows_triggers"].status == PASS
    FlowTriggerQueue.objects.filter(pk=row.pk).update(
        created_at=timezone.now() - timedelta(minutes=6)
    )
    result = _rows()["flows_triggers"]
    assert result.status == WARN and "tick behind: 1" in result.detail
    FlowTriggerQueue.objects.all().delete()
    for reason in ("depth", "depth", "throttled"):
        AuditLog.objects.create(
            action="flow.trigger_dropped", metadata={"flow": str(flow.pk), "reason": reason}
        )
    result = _rows()["flows_triggers"]
    assert result.status == WARN and "depth=2, throttled=1" in result.detail
    assert SECRET_NAME not in result.detail

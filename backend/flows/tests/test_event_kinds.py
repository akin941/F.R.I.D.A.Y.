"""Phase 18 D5: `flows.run_finished` -- emitted once per run when the run
becomes terminal (engine end, pre-start failure, reaper, lost dispatch,
owner cancel), after commit; subject = the flow id, attrs `status` only;
the subject callbacks scoped by `for_actor()`.

The flows conftest makes `flows.services`' own `on_commit` immediate (the
run dispatch); `core.events` uses the real `on_commit`, captured here."""

import uuid
from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone

from accounts.services import register_user
from core import events
from core.channels import CHANNEL_WEB
from flows import engine, services
from flows.event_kinds import RUN_FINISHED
from flows.models import FlowRun

pytestmark = pytest.mark.django_db


def definition(*steps):
    return {"schema": 1, "trigger": {"kind": "manual"}, "steps": list(steps)}


NOTIFY = {"id": "a", "kind": "notify", "text": "x"}


def make_flow(owner, workspace, name="Test", *steps):
    return services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name=name,
        definition=definition(*(steps or (NOTIFY,))),
    )


@pytest.fixture
def received():
    seen = []

    def handler(event):
        seen.append(event)

    events.subscribe(RUN_FINISHED, handler)
    yield seen
    events.unsubscribe(RUN_FINISHED, handler)


def test_a_run_emits_once_on_success(
    owner, workspace, received, django_capture_on_commit_callbacks
):
    flow = make_flow(owner, workspace)
    with django_capture_on_commit_callbacks(execute=True):
        run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
        run.refresh_from_db()
        engine.execute(run)  # a duplicate delivery: not claimed, no event
    assert run.status == FlowRun.Status.SUCCEEDED
    assert len(received) == 1
    event = received[0]
    assert (event.workspace_id, event.subject) == (str(workspace.pk), str(flow.pk))
    assert dict(event.attrs) == {"status": "succeeded"}


def test_a_failed_run_emits_failed(
    owner, workspace, received, django_capture_on_commit_callbacks, settings
):
    settings.FLOWS_STEP_OUTPUT_MAX_BYTES = 100
    flow = make_flow(
        owner, workspace, "Big", {"id": "a", "kind": "transform", "set": {"x": "y" * 500}}
    )
    with django_capture_on_commit_callbacks(execute=True):
        run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    run.refresh_from_db()
    assert run.status == FlowRun.Status.FAILED
    assert [dict(e.attrs) for e in received] == [{"status": "failed"}]


def test_a_rolled_back_run_end_fires_nothing(
    owner, workspace, received, django_capture_on_commit_callbacks, monkeypatch
):
    flow = make_flow(owner, workspace)
    monkeypatch.setattr(services, "_dispatch", lambda run_id: None)
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                engine.execute(run)
                raise RuntimeError("roll back")
    assert received == []


def test_an_owner_cancel_emits_cancelled_once(
    owner, workspace, received, django_capture_on_commit_callbacks, monkeypatch
):
    flow = make_flow(owner, workspace)
    monkeypatch.setattr(services, "_dispatch", lambda run_id: None)
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    with django_capture_on_commit_callbacks(execute=True):
        services.cancel_run(run, actor=owner, channel=CHANNEL_WEB)
        run.refresh_from_db()
        engine.execute(run)  # cancelled before the claim: nothing more
    assert [dict(e.attrs) for e in received] == [{"status": "cancelled"}]


def test_a_lost_dispatch_emits_failed(
    owner, workspace, received, django_capture_on_commit_callbacks, monkeypatch
):
    from flows import tasks

    def boom(*args, **kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.execute_run, "delay", boom)
    flow = make_flow(owner, workspace)
    with django_capture_on_commit_callbacks(execute=True):
        services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    assert [dict(e.attrs) for e in received] == [{"status": "failed"}]


def test_the_reaper_emits_failed(
    owner, workspace, received, django_capture_on_commit_callbacks, monkeypatch
):
    flow = make_flow(owner, workspace)
    monkeypatch.setattr(services, "_dispatch", lambda run_id: None)
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    FlowRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(days=1))
    with django_capture_on_commit_callbacks(execute=True):
        services._reap_stuck(workspace)
        services._reap_stuck(workspace)
    assert [(e.subject, dict(e.attrs)) for e in received] == [(str(flow.pk), {"status": "failed"})]


def test_a_pre_start_failure_emits_failed(
    owner, workspace, received, django_capture_on_commit_callbacks, monkeypatch
):
    flow = make_flow(owner, workspace)
    monkeypatch.setattr(services, "_dispatch", lambda run_id: None)
    run = services.request_run(flow, actor=owner, channel=CHANNEL_WEB)
    with django_capture_on_commit_callbacks(execute=True):
        engine._fail_before_start(run, "allowlist_drift")
        engine._fail_before_start(run, "allowlist_drift")
    assert [dict(e.attrs) for e in received] == [{"status": "failed"}]


def test_subjects_are_the_workspaces_live_flows(owner, workspace, member):
    flow = make_flow(owner, workspace, "Sabah özeti")
    assert events.list_subjects(RUN_FINISHED, workspace, owner) == [(str(flow.pk), "Sabah özeti")]
    assert events.list_subjects(RUN_FINISHED, workspace, member) == []


def test_validate_is_scoped_by_for_actor(owner, workspace, member, firm):
    flow = make_flow(owner, workspace)
    foreign = make_flow(owner, firm)
    outsider = register_user(email="out@test.dev", password="Str0ngDevPass!42", name="Out")
    assert events.validate_subject(RUN_FINISHED, workspace, owner, str(flow.pk)) is True
    assert events.validate_subject(RUN_FINISHED, workspace, member, str(flow.pk)) is False
    # Another workspace's flow, through this workspace: refused.
    assert events.validate_subject(RUN_FINISHED, workspace, owner, str(foreign.pk)) is False
    assert events.validate_subject(RUN_FINISHED, firm, owner, str(foreign.pk)) is True
    assert events.validate_subject(RUN_FINISHED, firm, outsider, str(foreign.pk)) is False
    assert events.validate_subject(RUN_FINISHED, workspace, owner, str(uuid.uuid4())) is False

"""Phase 18 D6: firing -- the `core.events` subscriber marks matching
intents `fired` once, after commit, in one statement, and does nothing
else; never another workspace's intent, never an expired, cancelled or
mismatching one; a reconnect storm of `nodes.came_online` fires each intent
once and the per-workspace cap holds."""

import uuid
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from ai_core.models import ModelUsage
from approvals.models import ApprovalRequest
from assistant.models import Message
from core import events
from core.channels import CHANNEL_WEB
from intents import handlers, services
from intents.models import StandingIntent
from intents.tests.conftest import create, make_node, make_task
from proactive.models import ProactiveNotice
from tasks.services import complete_task

pytestmark = pytest.mark.django_db


def _complete(task, owner, capture):
    with capture(execute=True):
        with transaction.atomic():
            complete_task(task=task, actor=owner)


def test_the_intents_handler_is_subscribed_to_every_supported_kind():
    for name in services.SUPPORTED_KINDS:
        assert events.get_kind(name) is not None, name
        assert handlers.on_event in events.subscribers(name), name


def test_a_matching_event_fires_the_intent_once(
    owner, workspace, task, django_capture_on_commit_callbacks
):
    exact = create(workspace, owner, subject=str(task.pk))
    anything = create(workspace, owner)
    other_task = make_task(workspace, owner, "Başka")
    other = create(workspace, owner, subject=str(other_task.pk))
    _complete(task, owner, django_capture_on_commit_callbacks)
    exact.refresh_from_db()
    anything.refresh_from_db()
    other.refresh_from_db()
    assert exact.status == anything.status == "fired"
    assert exact.fired_at is not None and exact.fired_event_id
    assert other.status == "active"
    first_fired_at = exact.fired_at
    # The other task completes: only `other` fires; `exact` and `anything`
    # are one-shot and stay as they were.
    _complete(other_task, owner, django_capture_on_commit_callbacks)
    exact.refresh_from_db()
    anything.refresh_from_db()
    other.refresh_from_db()
    assert other.status == "fired"
    assert exact.fired_at == first_fired_at


def test_firing_has_no_other_effect(owner, workspace, task):
    # The dispatch alone (completing a task has its own work-log effects).
    create(workspace, owner)
    before = (
        ModelUsage.objects.count(),
        Message.objects.count(),
        ApprovalRequest.objects.count(),
        ProactiveNotice.objects.count(),
    )
    event = events.build_event(
        "tasks.completed", workspace_id=workspace.pk, subject=str(task.pk), attrs={}
    )
    assert events.dispatch(event) >= 1
    assert StandingIntent.objects.get().status == "fired"
    after = (
        ModelUsage.objects.count(),
        Message.objects.count(),
        ApprovalRequest.objects.count(),
        ProactiveNotice.objects.count(),
    )
    assert before == after


def test_the_handler_is_one_statement(owner, workspace):
    create(workspace, owner)
    event = events.build_event(
        "tasks.completed", workspace_id=workspace.pk, subject=str(uuid.uuid4()), attrs={}
    )
    with CaptureQueriesContext(connection) as queries:
        assert handlers.fire_matching(event) == 1
    assert len(queries.captured_queries) == 1
    assert queries.captured_queries[0]["sql"].lstrip().upper().startswith("UPDATE")


def test_a_rolled_back_completion_fires_nothing(
    owner, workspace, task, django_capture_on_commit_callbacks
):
    intent = create(workspace, owner)
    with django_capture_on_commit_callbacks(execute=True):
        try:
            with transaction.atomic():
                complete_task(task=task, actor=owner)
                raise RuntimeError("rollback")
        except RuntimeError:
            pass
    intent.refresh_from_db()
    assert intent.status == "active"


def test_never_another_workspace(
    owner, workspace, member, member_workspace, django_capture_on_commit_callbacks
):
    mine = create(workspace, owner)
    # The member's own personal-workspace intent (rows only: the member is
    # not the installation owner, so it is written directly).
    theirs = StandingIntent.objects.create(
        workspace=member_workspace,
        created_by=member,
        label="Onların",
        event_kind="tasks.completed",
        expires_at=timezone.now() + timedelta(hours=1),
    )
    their_task = make_task(member_workspace, member, "Onların görevi")
    _complete(their_task, member, django_capture_on_commit_callbacks)
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert mine.status == "active" and theirs.status == "fired"


def test_expired_cancelled_and_mismatching_intents_never_fire(
    owner, workspace, task, django_capture_on_commit_callbacks
):
    expired = create(workspace, owner)
    StandingIntent.objects.filter(pk=expired.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    cancelled = create(workspace, owner)
    services.cancel_intent(intent=cancelled, actor=owner, channel=CHANNEL_WEB)
    other_kind = create(workspace, owner, event_kind="approvals.decided")
    _complete(task, owner, django_capture_on_commit_callbacks)
    assert StandingIntent.all_objects.get(pk=expired.pk).status == "active"
    assert StandingIntent.all_objects.get(pk=cancelled.pk).status == "cancelled"
    assert StandingIntent.all_objects.get(pk=other_kind.pk).status == "active"


def test_a_condition_matches_only_its_attr(owner, workspace):
    approved = create(
        workspace, owner, event_kind="approvals.decided", condition="decision=approved"
    )
    anything = create(workspace, owner, event_kind="approvals.decided")
    rejected_event = events.build_event(
        "approvals.decided",
        workspace_id=workspace.pk,
        subject=str(uuid.uuid4()),
        attrs={"decision": "rejected"},
    )
    assert handlers.fire_matching(rejected_event) == 1
    approved.refresh_from_db()
    anything.refresh_from_db()
    assert approved.status == "active" and anything.status == "fired"


def test_a_reconnect_storm_fires_once_and_the_cap_holds(owner, workspace, settings):
    node = make_node(owner)
    settings.INTENTS_MAX_FIRED_PER_DAY = 2
    watched = create(workspace, owner, event_kind="nodes.came_online", subject=str(node.pk))
    assert watched.subject_label.startswith("Cihaz: ")
    others = [create(workspace, owner, event_kind="nodes.came_online") for _ in range(3)]
    storm = [
        events.build_event(
            "nodes.came_online", workspace_id=workspace.pk, subject=str(node.pk), attrs={}
        )
        for _ in range(50)
    ]
    fired = [handlers.fire_matching(event) for event in storm]
    # The first event fires all four matching intents at once (the cap is
    # checked per statement); every later one fires nothing: one-shot.
    assert fired[0] == 4 and sum(fired[1:]) == 0
    # The cap now holds: a fresh intent does not fire until the 24 h window
    # has room again.
    late = create(workspace, owner, event_kind="nodes.came_online")
    assert handlers.fire_matching(storm[0]) == 0
    late.refresh_from_db()
    assert late.status == "active"
    StandingIntent.objects.filter(status="fired").update(
        fired_at=timezone.now() - timedelta(hours=25)
    )
    assert handlers.fire_matching(storm[0]) == 1
    assert all(StandingIntent.objects.get(pk=o.pk).status == "fired" for o in others)


def test_a_handler_failure_never_breaks_the_emitter(
    owner, workspace, task, django_capture_on_commit_callbacks, monkeypatch
):
    create(workspace, owner)

    def boom(event, *, now=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(handlers, "fire_matching", boom)
    _complete(task, owner, django_capture_on_commit_callbacks)
    task.refresh_from_db()
    assert task.status == "done"
    assert StandingIntent.objects.get().status == "active"


@pytest.fixture(autouse=True)
def _clear_cache():
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


def test_a_cap_drop_is_logged_with_counts_only(owner, workspace, settings, caplog):
    settings.INTENTS_MAX_FIRED_PER_DAY = 1
    create(workspace, owner, label="Gizli etiket")
    event = events.build_event(
        "tasks.completed", workspace_id=workspace.pk, subject=str(uuid.uuid4()), attrs={}
    )
    assert handlers.fire_matching(event) == 1
    held = create(workspace, owner, label="İkinci gizli etiket")
    with caplog.at_level("WARNING", logger="intents.handlers"):
        assert handlers.fire_matching(event) == 0
    held.refresh_from_db()
    assert held.status == "active"
    records = [r for r in caplog.records if r.name == "intents.handlers"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "fire_dropped_by_daily_cap" in message
    assert f"workspace={workspace.pk}" in message and "dropped=1" in message
    assert "etiket" not in message


def test_a_storm_past_the_cap_logs_once_per_day(owner, workspace, settings, caplog):
    settings.INTENTS_MAX_FIRED_PER_DAY = 1
    create(workspace, owner)
    event = events.build_event(
        "tasks.completed", workspace_id=workspace.pk, subject=str(uuid.uuid4()), attrs={}
    )
    assert handlers.fire_matching(event) == 1
    create(workspace, owner)
    with caplog.at_level("WARNING", logger="intents.handlers"):
        for _ in range(20):
            assert handlers.fire_matching(event) == 0
    records = [r for r in caplog.records if r.name == "intents.handlers"]
    assert len(records) == 1
    assert "fire_dropped_by_daily_cap" in records[0].getMessage()


def test_a_cache_failure_fails_open(owner, workspace, settings, caplog, monkeypatch):
    settings.INTENTS_MAX_FIRED_PER_DAY = 1
    create(workspace, owner)
    event = events.build_event(
        "tasks.completed", workspace_id=workspace.pk, subject=str(uuid.uuid4()), attrs={}
    )
    assert handlers.fire_matching(event) == 1
    create(workspace, owner)

    def broken(*args, **kwargs):
        raise ConnectionError("cache down")

    monkeypatch.setattr(handlers.cache, "add", broken)
    with caplog.at_level("WARNING", logger="intents.handlers"):
        assert handlers.fire_matching(event) == 0
        assert handlers.fire_matching(event) == 0
    assert len([r for r in caplog.records if r.name == "intents.handlers"]) == 2


def test_nothing_matching_logs_nothing(owner, workspace, caplog):
    event = events.build_event(
        "tasks.completed", workspace_id=workspace.pk, subject=str(uuid.uuid4()), attrs={}
    )
    with caplog.at_level("WARNING", logger="intents.handlers"):
        assert handlers.fire_matching(event) == 0
    assert not [r for r in caplog.records if r.name == "intents.handlers"]

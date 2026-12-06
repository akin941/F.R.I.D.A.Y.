"""Phase 18 D5: `tasks.completed` -- emitted by `complete_task` once, after
commit, never on rollback; the subject callbacks scoped by `for_actor()`."""

import uuid

import pytest
from django.db import transaction
from django.utils import timezone

from accounts.services import register_user
from core import events
from tasks.event_kinds import COMPLETED
from tasks.models import Task
from tasks.services import cancel_task, complete_task, create_task
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

PASSWORD = "Str0ngDevPass!42"


@pytest.fixture
def owner():
    return register_user(email="owner@test.dev", password=PASSWORD, name="Owner")


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture
def outsider():
    return register_user(email="outsider@test.dev", password=PASSWORD, name="Outsider")


@pytest.fixture
def received():
    seen = []

    def handler(event):
        seen.append(event)

    events.subscribe(COMPLETED, handler)
    yield seen
    events.unsubscribe(COMPLETED, handler)


def test_complete_task_emits_once_after_commit(
    workspace, owner, received, django_capture_on_commit_callbacks
):
    task = create_task(workspace=workspace, actor=owner, title="Süt al")
    with django_capture_on_commit_callbacks(execute=True):
        complete_task(task=task, actor=owner)
        complete_task(task=task, actor=owner)  # idempotent repeat: no second event
    assert len(received) == 1
    event = received[0]
    assert (event.kind, event.workspace_id, event.subject) == (
        COMPLETED,
        str(workspace.pk),
        str(task.pk),
    )
    assert dict(event.attrs) == {}  # never the title


def test_a_rolled_back_completion_fires_nothing(
    workspace, owner, received, django_capture_on_commit_callbacks
):
    task = create_task(workspace=workspace, actor=owner, title="Süt al")
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                complete_task(task=task, actor=owner)
                raise RuntimeError("roll back")
    assert received == []
    task.refresh_from_db()
    assert task.status == Task.Status.OPEN


def test_cancel_does_not_emit_completed(
    workspace, owner, received, django_capture_on_commit_callbacks
):
    task = create_task(workspace=workspace, actor=owner, title="Süt al")
    with django_capture_on_commit_callbacks(execute=True):
        cancel_task(task=task, actor=owner)
    assert received == []


def test_a_handler_error_never_breaks_complete_task(
    workspace, owner, django_capture_on_commit_callbacks
):
    def broken(event):
        raise RuntimeError("boom")

    events.subscribe(COMPLETED, broken)
    try:
        task = create_task(workspace=workspace, actor=owner, title="Süt al")
        with django_capture_on_commit_callbacks(execute=True):
            done = complete_task(task=task, actor=owner)
    finally:
        events.unsubscribe(COMPLETED, broken)
    assert done.status == Task.Status.DONE


def test_subjects_are_the_actors_open_tasks(workspace, owner, outsider):
    open_task = create_task(workspace=workspace, actor=owner, title="Açık")
    done = create_task(workspace=workspace, actor=owner, title="Bitti")
    complete_task(task=done, actor=owner)
    linky = create_task(workspace=workspace, actor=owner, title="see https://x.example")
    # Newest first among undated tasks; a refused label shape falls back to
    # the Friday word.
    assert events.list_subjects(COMPLETED, workspace, owner) == [
        (str(linky.pk), "görev"),
        (str(open_task.pk), "Açık"),
    ]
    assert events.list_subjects(COMPLETED, workspace, outsider) == []


def test_validate_is_scoped_by_for_actor(workspace, owner, outsider):
    task = create_task(workspace=workspace, actor=owner, title="Açık")
    other_owner = register_user(email="other@test.dev", password=PASSWORD, name="Other")
    other_ws = Workspace.objects.get(owner=other_owner)
    foreign = create_task(workspace=other_ws, actor=other_owner, title="Yabancı")
    assert events.validate_subject(COMPLETED, workspace, owner, str(task.pk)) is True
    assert events.validate_subject(COMPLETED, workspace, outsider, str(task.pk)) is False
    # Another workspace's task, through this workspace: refused.
    assert events.validate_subject(COMPLETED, workspace, owner, str(foreign.pk)) is False
    assert events.validate_subject(COMPLETED, workspace, owner, str(uuid.uuid4())) is False
    assert events.validate_subject(COMPLETED, workspace, owner, "not-a-uuid") is False
    # A trashed task is gone for the live manager.
    Task.objects.filter(pk=task.pk).update(deleted_at=timezone.now())
    assert events.validate_subject(COMPLETED, workspace, owner, str(task.pk)) is False

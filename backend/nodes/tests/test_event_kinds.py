"""Phase 18 D5: `nodes.came_online` -- emitted by `record_hello` (a new
node session) once, after commit, never on rollback; no attrs (never the
reported versions); online only (a heartbeat emits nothing); the subject
callbacks are the actor's own nodes through `for_actor()`."""

import uuid

import pytest
from django.db import transaction

from accounts.services import register_user
from core import events
from nodes import presence
from nodes.event_kinds import CAME_ONLINE

pytestmark = pytest.mark.django_db


@pytest.fixture
def received():
    seen = []

    def handler(event):
        seen.append(event)

    events.subscribe(CAME_ONLINE, handler)
    yield seen
    events.unsubscribe(CAME_ONLINE, handler)


def test_hello_emits_once_after_commit(make_node, received, django_capture_on_commit_callbacks):
    node = make_node().node
    with django_capture_on_commit_callbacks(execute=True):
        presence.record_hello(node, node_version="1.2.3", os_version="macOS 15")
    assert len(received) == 1
    event = received[0]
    assert (event.workspace_id, event.subject) == (str(node.workspace_id), str(node.pk))
    assert dict(event.attrs) == {}  # never the versions the node reported


def test_a_heartbeat_emits_nothing(make_node, received, django_capture_on_commit_callbacks):
    node = make_node().node
    with django_capture_on_commit_callbacks(execute=True):
        presence.record_heartbeat(node, spool_count=1, spool_bytes=10)
    assert received == []


def test_a_rolled_back_hello_fires_nothing(make_node, received, django_capture_on_commit_callbacks):
    node = make_node().node
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                presence.record_hello(node, node_version="1", os_version="2")
                raise RuntimeError("roll back")
    assert received == []


def test_a_handler_error_never_breaks_hello(make_node, django_capture_on_commit_callbacks):
    def broken(event):
        raise RuntimeError("boom")

    events.subscribe(CAME_ONLINE, broken)
    node = make_node().node
    try:
        with django_capture_on_commit_callbacks(execute=True):
            presence.record_hello(node, node_version="9.9", os_version="x")
    finally:
        events.unsubscribe(CAME_ONLINE, broken)
    node.refresh_from_db()
    assert node.node_version == "9.9" and node.last_heartbeat_at is not None


def test_subjects_are_the_actors_own_nodes(make_node, owner, personal):
    node = make_node("Çalışma Mac'i").node
    assert events.list_subjects(CAME_ONLINE, personal, owner) == [
        (str(node.pk), "Cihaz: Çalışma Mac'i")
    ]
    outsider = register_user(email="out@test.dev", password="Str0ngDevPass!42", name="Out")
    assert events.list_subjects(CAME_ONLINE, personal, outsider) == []


def test_validate_is_scoped_by_for_actor(make_node, owner, personal, firm):
    node = make_node().node
    outsider = register_user(email="out@test.dev", password="Str0ngDevPass!42", name="Out")
    assert events.validate_subject(CAME_ONLINE, personal, owner, str(node.pk)) is True
    # The node lives in the personal workspace: never through another one.
    assert events.validate_subject(CAME_ONLINE, firm, owner, str(node.pk)) is False
    assert events.validate_subject(CAME_ONLINE, personal, outsider, str(node.pk)) is False
    assert events.validate_subject(CAME_ONLINE, personal, owner, str(uuid.uuid4())) is False

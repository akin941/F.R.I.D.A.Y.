"""Phase 18 D5: `approvals.decided` -- emitted once per decision (approve,
reject, the decision-time expiry, a revoke, the expiry sweep) after
commit, never on rollback; attrs `decision` only; the subject callbacks
scoped by `for_actor()`."""

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import transaction
from django.utils import timezone

from accounts.services import register_user
from approvals.event_kinds import DECIDED
from approvals.models import ApprovalRequest
from approvals.services import (
    ApprovalExpired,
    approve_request,
    reject_request,
    revoke_request,
)
from approvals.tasks import sweep_expired_approval_requests
from core import events
from core.channels import CHANNEL_WEB
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

PASSWORD = "Str0ngDevPass!42"


@pytest.fixture
def owner():
    return register_user(email="owner@test.dev", password=PASSWORD, name="Owner")


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture(autouse=True)
def gated_tool(monkeypatch):
    tool = SimpleNamespace(gated=True, create_execution=lambda req: None, dispatch=lambda e: None)
    monkeypatch.setattr("approvals.services._resolve_tool", lambda name: None)
    return tool


@pytest.fixture
def received():
    seen = []

    def handler(event):
        seen.append(event)

    events.subscribe(DECIDED, handler)
    yield seen
    events.unsubscribe(DECIDED, handler)


def make_request(workspace, owner, **overrides):
    fields = {"workspace": workspace, "tool_name": "some_gated_tool", "requested_by": owner}
    fields.update(overrides)
    return ApprovalRequest.objects.create(**fields)


def _age(request, hours):
    ApprovalRequest.objects.filter(pk=request.pk).update(
        created_at=timezone.now() - timedelta(hours=hours)
    )
    request.refresh_from_db()


@pytest.mark.parametrize(
    ("decide", "decision"),
    [(approve_request, "approved"), (reject_request, "rejected")],
)
def test_a_decision_emits_once_after_commit(
    workspace, owner, received, django_capture_on_commit_callbacks, decide, decision
):
    request = make_request(workspace, owner)
    with django_capture_on_commit_callbacks(execute=True):
        decide(approval_request=request, actor=owner, channel=CHANNEL_WEB)
    assert len(received) == 1
    event = received[0]
    assert (event.workspace_id, event.subject) == (str(workspace.pk), str(request.pk))
    assert dict(event.attrs) == {"decision": decision}


def test_a_rolled_back_decision_fires_nothing(
    workspace, owner, received, django_capture_on_commit_callbacks
):
    request = make_request(workspace, owner)
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                approve_request(approval_request=request, actor=owner, channel=CHANNEL_WEB)
                raise RuntimeError("roll back")
    assert received == []


def test_the_decision_time_expiry_emits_expired(
    workspace, owner, received, django_capture_on_commit_callbacks, settings
):
    request = make_request(workspace, owner)
    _age(request, settings.APPROVAL_REQUEST_TTL_HOURS + 1)
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(ApprovalExpired):
            approve_request(approval_request=request, actor=owner, channel=CHANNEL_WEB)
    assert [dict(e.attrs) for e in received] == [{"decision": "expired"}]


def test_a_revoke_emits_expired_once(
    workspace, owner, received, django_capture_on_commit_callbacks
):
    request = make_request(workspace, owner)
    with django_capture_on_commit_callbacks(execute=True):
        revoke_request(approval_request=request, actor=None)
        revoke_request(approval_request=request, actor=None)  # no longer pending: no-op
    assert [dict(e.attrs) for e in received] == [{"decision": "expired"}]


def test_the_sweep_emits_expired_per_request(
    workspace, owner, received, django_capture_on_commit_callbacks, settings
):
    stale = make_request(workspace, owner)
    make_request(workspace, owner)  # fresh: untouched
    _age(stale, settings.APPROVAL_REQUEST_TTL_HOURS + 1)
    with django_capture_on_commit_callbacks(execute=True):
        assert sweep_expired_approval_requests() == 1
        assert sweep_expired_approval_requests() == 0
    assert [(e.subject, dict(e.attrs)) for e in received] == [
        (str(stale.pk), {"decision": "expired"})
    ]


def test_a_handler_error_never_breaks_the_decision(
    workspace, owner, django_capture_on_commit_callbacks
):
    def broken(event):
        raise RuntimeError("boom")

    events.subscribe(DECIDED, broken)
    request = make_request(workspace, owner)
    try:
        with django_capture_on_commit_callbacks(execute=True):
            decided = reject_request(approval_request=request, actor=owner, channel=CHANNEL_WEB)
    finally:
        events.unsubscribe(DECIDED, broken)
    assert decided.status == ApprovalRequest.Status.REJECTED


def test_subjects_are_pending_cards_with_a_template_label(workspace, owner):
    pending = make_request(workspace, owner)
    make_request(workspace, owner, status=ApprovalRequest.Status.APPROVED)
    outsider = register_user(email="out@test.dev", password=PASSWORD, name="Out")
    assert events.list_subjects(DECIDED, workspace, owner) == [
        (str(pending.pk), "Onay: some_gated_tool")
    ]
    assert events.list_subjects(DECIDED, workspace, outsider) == []


def test_validate_is_scoped_by_for_actor(workspace, owner):
    request = make_request(workspace, owner)
    other = register_user(email="other@test.dev", password=PASSWORD, name="Other")
    other_ws = Workspace.objects.get(owner=other)
    foreign = make_request(other_ws, other)
    assert events.validate_subject(DECIDED, workspace, owner, str(request.pk)) is True
    assert events.validate_subject(DECIDED, workspace, owner, str(foreign.pk)) is False
    assert events.validate_subject(DECIDED, workspace, other, str(request.pk)) is False
    assert events.validate_subject(DECIDED, workspace, owner, str(uuid.uuid4())) is False

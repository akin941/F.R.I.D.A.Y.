"""Phase 7b D4: voice drafts -- expiry (WORKSHOP_DRAFT_TTL_HOURS), the live
cap, the minute sweep (hard-deletes a draft a day after it stopped being
live), and `POST calls` with a `draft`: a live draft is marked used and
recorded on the call; an expired, foreign, used or dismissed one is
`invalid` and nothing is created. The call's text is what the owner sent.
The draft text never reaches an audit row or a log line."""

import json
import logging
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.modules.workshop import drafts, tasks
from apps.modules.workshop.models import WorkshopBuild, WorkshopCall, WorkshopDraft
from apps.modules.workshop.tests.conftest import BASE
from apps.modules.workshop.tests.test_permissions_drafts import make_draft
from audit.models import AuditLog

pytestmark = pytest.mark.django_db


def test_a_draft_expires_after_its_ttl(owner, workspace, settings):
    settings.WORKSHOP_DRAFT_TTL_HOURS = 2
    now = timezone.now()
    draft = drafts.create_draft(
        draft_id=uuid.uuid4(), workspace=workspace, actor=owner, text="x", source="voice", now=now
    )
    assert draft.expires_at == now + timedelta(hours=2)
    rows = WorkshopDraft.objects.filter(workspace=workspace)
    assert drafts.live(rows, now=now + timedelta(hours=1, minutes=59)).exists()
    assert not drafts.live(rows, now=now + timedelta(hours=2)).exists()


def test_the_live_cap_is_rechecked_in_the_commit(owner, workspace, settings):
    settings.WORKSHOP_MAX_LIVE_DRAFTS = 2
    make_draft(owner, workspace)
    make_draft(owner, workspace, used_at=timezone.now())  # not live: not counted
    make_draft(owner, workspace)
    with pytest.raises(drafts.TooManyDrafts):
        make_draft(owner, workspace)
    assert WorkshopDraft.objects.count() == 3


def test_the_sweep_deletes_a_day_after_a_draft_stopped_being_live(owner, workspace):
    now = timezone.now()
    day = timedelta(days=1)
    keep = [
        make_draft(owner, workspace),
        make_draft(owner, workspace, expires_at=now - timedelta(hours=23)),
        make_draft(owner, workspace, used_at=now - timedelta(hours=23)),
        make_draft(owner, workspace, dismissed_at=now - timedelta(hours=23)),
    ]
    sweep = [
        make_draft(owner, workspace, expires_at=now - day - timedelta(minutes=1)),
        make_draft(owner, workspace, used_at=now - day - timedelta(minutes=1)),
        make_draft(owner, workspace, dismissed_at=now - day - timedelta(minutes=1)),
    ]
    result = tasks.sweep_calls()
    assert result["drafts_deleted"] == 3
    remaining = set(WorkshopDraft.objects.values_list("pk", flat=True))
    assert remaining == {draft.pk for draft in keep}
    assert not remaining & {draft.pk for draft in sweep}


def _post(client, **body):
    return client.post(f"{BASE}/calls", {"text": "x", "mode": "new", **body}, format="json")


def test_post_calls_with_a_live_draft_marks_it_used(
    owner, workspace, web_client, django_capture_on_commit_callbacks
):
    draft = make_draft(owner, workspace, text="bana bir saat mekanizması tasarla")
    client = web_client(owner)
    with django_capture_on_commit_callbacks(execute=False):
        response = _post(client, text="bana iki dişli bir saat yap", draft=str(draft.pk))
    assert response.status_code == 202, response.content
    assert response.data["call"]["draft"] == str(draft.pk)
    call = WorkshopCall.objects.get()
    assert call.draft_id == draft.pk
    # The call's text is what the owner sent, whatever the draft said.
    assert call.instruction == "bana iki dişli bir saat yap"
    draft.refresh_from_db()
    assert draft.used_at is not None
    assert client.get(f"{BASE}/drafts/{draft.pk}").status_code == 404


@pytest.mark.parametrize("state", ["expired", "used", "dismissed", "foreign", "unknown"])
def test_post_calls_with_a_dead_or_foreign_draft_is_invalid(
    owner, workspace, member, member_workspace, web_client, state
):
    now = timezone.now()
    if state == "foreign":
        draft_id = make_draft(member, member_workspace).pk
    elif state == "unknown":
        draft_id = uuid.uuid4()
    else:
        field = {"expired": "expires_at", "used": "used_at", "dismissed": "dismissed_at"}[state]
        value = now - timedelta(minutes=1) if state == "expired" else now
        draft_id = make_draft(owner, workspace, **{field: value}).pk
    response = _post(web_client(owner), draft=str(draft_id))
    assert (response.status_code, response.data["code"]) == (400, "invalid")
    assert not WorkshopCall.objects.exists()
    assert not WorkshopBuild.all_objects.exists()
    if state == "foreign":
        assert WorkshopDraft.objects.get(pk=draft_id).used_at is None


def test_a_refused_call_leaves_the_draft_live(owner, workspace, web_client):
    draft = make_draft(owner, workspace)
    response = _post(web_client(owner), text="", draft=str(draft.pk))
    assert response.status_code == 400
    draft.refresh_from_db()
    assert draft.used_at is None


def test_a_draft_is_used_at_most_once(
    owner, workspace, web_client, django_capture_on_commit_callbacks
):
    draft = make_draft(owner, workspace)
    client = web_client(owner)
    with django_capture_on_commit_callbacks(execute=False):
        assert _post(client, draft=str(draft.pk)).status_code == 202
    WorkshopCall.objects.update(status=WorkshopCall.Status.SUCCEEDED)
    again = _post(client, draft=str(draft.pk))
    assert (again.status_code, again.data["code"]) == (400, "invalid")
    assert WorkshopCall.objects.count() == 1


def test_the_draft_text_never_reaches_an_audit_row_or_a_log_line(
    owner, workspace, web_client, caplog
):
    secret = "zümrüt yeşili gizli kutu"
    with caplog.at_level(logging.DEBUG):
        draft = make_draft(owner, workspace, text=secret)
        client = web_client(owner)
        client.get(f"{BASE}/drafts/{draft.pk}")
        client.post(f"{BASE}/drafts/{draft.pk}/dismiss")
        tasks.sweep_calls()
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {"workshop.draft_created", "workshop.draft_dismissed"} <= actions
    for row in AuditLog.objects.all():
        assert "zümrüt" not in json.dumps(row.metadata, ensure_ascii=False)
    assert "zümrüt" not in caplog.text

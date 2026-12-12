"""Phase 7b D13, branch 1's endpoints: `GET drafts`, `GET drafts/<id>`,
`POST drafts/<id>/dismiss` -- role x endpoint over the Phase 4 principals
(only the owner's web session passes), `personal_only` for a firm
workspace, 404 for another workspace's draft and for an expired, used or
dismissed one; no endpoint makes a model call or a Workshop call."""

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from ai_core.models import ModelUsage
from apps.modules.workshop import drafts
from apps.modules.workshop.models import WorkshopCall, WorkshopDraft
from apps.modules.workshop.tests.conftest import BASE, MATRIX

pytestmark = pytest.mark.django_db


def make_draft(owner, workspace, text="bana bir saat tasarla", **fields):
    draft = drafts.create_draft(
        draft_id=uuid.uuid4(), workspace=workspace, actor=owner, text=text, source="voice"
    )
    if fields:
        WorkshopDraft.objects.filter(pk=draft.pk).update(**fields)
        draft.refresh_from_db()
    return draft


@pytest.fixture
def rows(owner, workspace):
    return {"live": make_draft(owner, workspace)}


ENDPOINTS = {
    "list": lambda c, r: c.get(f"{BASE}/drafts"),
    "detail": lambda c, r: c.get(f"{BASE}/drafts/{r['live'].pk}"),
    "dismiss": lambda c, r: c.post(f"{BASE}/drafts/{r['live'].pk}/dismiss"),
}


def _state():
    return list(WorkshopDraft.objects.order_by("pk").values_list("pk", "opened_at", "dismissed_at"))


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, rows, endpoint, principal, expected):
    before = _state()
    response = ENDPOINTS[endpoint](principals(principal), rows)
    if expected == 200:
        assert 200 <= response.status_code < 300, getattr(response, "content", b"")[:300]
    else:
        assert response.status_code == expected, (endpoint, principal)
        assert _state() == before
    assert not ModelUsage.objects.exists()
    assert not WorkshopCall.objects.exists()


def test_the_owner_bodies(owner, workspace, rows, web_client):
    client = web_client(owner)
    older = make_draft(owner, workspace, text="atölyede bir kutu yap")
    WorkshopDraft.objects.filter(pk=older.pk).update(created_at=timezone.now() - timedelta(hours=1))
    listed = client.get(f"{BASE}/drafts")
    assert listed["Content-Type"].startswith("application/json")
    assert [row["id"] for row in listed.data["drafts"]] == [str(rows["live"].pk), str(older.pk)]
    assert listed.data["drafts"][0]["text"] == "bana bir saat tasarla"

    detail = client.get(f"{BASE}/drafts/{rows['live'].pk}")
    assert detail.status_code == 200
    assert set(detail.data) == {"id", "text", "source", "created_at", "expires_at", "opened_at"}
    first_open = detail.data["opened_at"]
    assert first_open is not None
    again = client.get(f"{BASE}/drafts/{rows['live'].pk}")
    assert again.data["opened_at"] == first_open

    dismissed = client.post(f"{BASE}/drafts/{rows['live'].pk}/dismiss")
    assert dismissed.status_code == 200 and dismissed.data["dismissed"] is True
    assert client.get(f"{BASE}/drafts/{rows['live'].pk}").status_code == 404
    assert [row["id"] for row in client.get(f"{BASE}/drafts").data["drafts"]] == [str(older.pk)]


def test_a_firm_workspace_is_refused_personal_only(owner, firm, rows, web_client):
    client = web_client(owner)
    for response in (
        client.get(f"{BASE}/drafts?workspace={firm.pk}"),
        client.get(f"{BASE}/drafts/{rows['live'].pk}?workspace={firm.pk}"),
        client.post(f"{BASE}/drafts/{rows['live'].pk}/dismiss?workspace={firm.pk}"),
    ):
        assert (response.status_code, response.data["reason"]) == (403, "personal_only")


def test_another_workspace_and_dead_drafts_are_not_found(
    owner, workspace, web_client, member, member_workspace
):
    theirs = make_draft(member, member_workspace)
    now = timezone.now()
    expired = make_draft(owner, workspace, expires_at=now - timedelta(minutes=1))
    used = make_draft(owner, workspace, used_at=now)
    gone = make_draft(owner, workspace, dismissed_at=now)
    client = web_client(owner)
    for draft in (theirs, expired, used, gone):
        assert client.get(f"{BASE}/drafts/{draft.pk}").status_code == 404
        assert client.post(f"{BASE}/drafts/{draft.pk}/dismiss").status_code == 404
    assert client.get(f"{BASE}/drafts/{uuid.uuid4()}").status_code == 404
    assert client.get(f"{BASE}/drafts?workspace={member_workspace.pk}").status_code == 404
    assert client.get(f"{BASE}/drafts").data["drafts"] == []
    theirs.refresh_from_db()
    assert theirs.opened_at is None and theirs.dismissed_at is None

"""Phase 18 D6: role x endpoint for every `/api/v1/intents` endpoint over
the Phase 4 principals, every PAT kind, a node secret and a node voice
token (only the owner's web session); a firm workspace is refused; another
workspace's intent is a 404; no delete (405); the kinds endpoint lists only
the actor's workspace's subjects; `notices_enabled` is visible."""

import pytest

from core.channels import CHANNEL_WEB
from intents import services
from intents.models import StandingIntent
from intents.tests.conftest import BASE, MATRIX, create, make_task

pytestmark = pytest.mark.django_db


@pytest.fixture
def rows(owner, workspace):
    active = create(workspace, owner)
    trashed = create(workspace, owner)
    services.cancel_intent(intent=trashed, actor=owner, channel=CHANNEL_WEB)
    return {"active": active, "trashed": StandingIntent.all_objects.get(pk=trashed.pk)}


ENDPOINTS = {
    "list": lambda c, r: c.get(BASE),
    "kinds": lambda c, r: c.get(f"{BASE}/kinds"),
    "create": lambda c, r: c.post(BASE, {"event_kind": "tasks.completed"}, format="json"),
    "detail": lambda c, r: c.get(f"{BASE}/{r['active'].pk}"),
    "edit": lambda c, r: c.patch(f"{BASE}/{r['active'].pk}", {"label": "Yeni"}, format="json"),
    "cancel": lambda c, r: c.post(f"{BASE}/{r['active'].pk}/cancel"),
    "restore": lambda c, r: c.post(f"{BASE}/{r['trashed'].pk}/restore"),
}


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, rows, endpoint, principal, expected):
    before = list(StandingIntent.all_objects.values_list("pk", "status", "label", "deleted_at"))
    response = ENDPOINTS[endpoint](principals(principal), rows)
    if expected == 200:
        assert response.status_code in (200, 201), response.content
    else:
        assert response.status_code == expected, response.content
        after = list(StandingIntent.all_objects.values_list("pk", "status", "label", "deleted_at"))
        assert sorted(before, key=str) == sorted(after, key=str)


def test_a_firm_workspace_is_refused(owner, firm, web_client):
    client = web_client(owner)
    for response in (
        client.get(f"{BASE}?workspace={firm.pk}"),
        client.get(f"{BASE}/kinds?workspace={firm.pk}"),
        client.post(
            f"{BASE}?workspace={firm.pk}", {"event_kind": "tasks.completed"}, format="json"
        ),
    ):
        assert response.status_code == 403, response.content
        assert response.data["code"] == "intent.permission_denied"
    assert not StandingIntent.all_objects.exists()


def test_another_workspace_is_not_found(owner, web_client, member, member_workspace):
    from django.utils import timezone

    theirs = StandingIntent.objects.create(
        workspace=member_workspace,
        created_by=member,
        label="Onların",
        event_kind="tasks.completed",
        expires_at=timezone.now() + timezone.timedelta(hours=1),
    )
    client = web_client(owner)
    assert client.get(f"{BASE}/{theirs.pk}").status_code == 404
    assert client.post(f"{BASE}/{theirs.pk}/cancel").status_code == 404
    assert client.get(f"{BASE}?workspace={member_workspace.pk}").status_code == 404
    theirs.refresh_from_db()
    assert theirs.deleted_at is None


def test_no_delete(owner, rows, web_client):
    response = web_client(owner).delete(f"{BASE}/{rows['active'].pk}")
    assert response.status_code == 405


def test_create_list_and_delivery_status(owner, workspace, web_client, task):
    client = web_client(owner)
    response = client.post(
        BASE,
        {"event_kind": "tasks.completed", "subject": str(task.pk), "ttl_hours": 24},
        format="json",
    )
    assert response.status_code == 201, response.content
    assert response.data["subject_label"] == "Raporu bitir"
    assert response.data["notices_enabled"] is False
    listing = client.get(BASE).data
    assert listing["notices_enabled"] is False and listing["active"] == 1
    assert [row["id"] for row in listing["intents"]] == [response.data["id"]]
    assert client.get(f"{BASE}?trashed=1").data["intents"] == []


def test_create_refusals_carry_codes(owner, workspace, web_client, member, member_workspace):
    client = web_client(owner)
    other = make_task(member_workspace, member)
    forged = client.post(
        BASE, {"event_kind": "tasks.completed", "subject": str(other.pk)}, format="json"
    )
    assert forged.status_code == 400 and forged.data["code"] == "intent.subject_invalid"
    unknown = client.post(BASE, {"event_kind": "memory.created"}, format="json")
    assert unknown.status_code == 400 and unknown.data["reason"] == "kind_invalid"
    assert not StandingIntent.all_objects.exists()


def test_the_cap_is_409(owner, workspace, web_client, settings):
    settings.INTENTS_MAX_ACTIVE = 1
    client = web_client(owner)
    assert client.post(BASE, {"event_kind": "tasks.completed"}, format="json").status_code == 201
    response = client.post(BASE, {"event_kind": "tasks.completed"}, format="json")
    assert response.status_code == 409 and response.data["code"] == "intent.limit"


def test_kinds_list_only_this_workspaces_subjects(
    owner, workspace, web_client, task, member, member_workspace
):
    make_task(member_workspace, member, "Başkasının görevi")
    kinds = web_client(owner).get(f"{BASE}/kinds").data["kinds"]
    names = [kind["event_kind"] for kind in kinds]
    assert names == sorted(services.SUPPORTED_KINDS)
    tasks_kind = next(kind for kind in kinds if kind["event_kind"] == "tasks.completed")
    assert tasks_kind["subjects"] == [{"id": str(task.pk), "label": "Raporu bitir"}]
    flows_kind = next(kind for kind in kinds if kind["event_kind"] == "flows.run_finished")
    assert {c["value"] for c in flows_kind["conditions"]} == {
        "status=succeeded",
        "status=failed",
        "status=cancelled",
    }


def test_edit_cancel_restore_round_trip(owner, workspace, web_client):
    intent = create(workspace, owner)
    client = web_client(owner)
    edited = client.patch(
        f"{BASE}/{intent.pk}", {"label": "Haber ver", "ttl_hours": 5}, format="json"
    )
    assert edited.status_code == 200 and edited.data["label"] == "Haber ver"
    bad = client.patch(f"{BASE}/{intent.pk}", {"label": "<script>"}, format="json")
    assert bad.status_code == 400 and bad.data["code"] == "intent.invalid"
    cancelled = client.post(f"{BASE}/{intent.pk}/cancel")
    assert cancelled.status_code == 200 and cancelled.data["status"] == "cancelled"
    assert client.get(f"{BASE}?trashed=1").data["intents"][0]["id"] == str(intent.pk)
    restored = client.post(f"{BASE}/{intent.pk}/restore")
    assert restored.status_code == 200 and restored.data["status"] == "active"
    again = client.post(f"{BASE}/{intent.pk}/restore")
    assert again.status_code == 400 and again.data["code"] == "intent.invalid_transition"

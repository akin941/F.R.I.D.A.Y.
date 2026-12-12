"""Phase 7 D7, branch 2a's endpoints: `POST calls`, `GET calls/<id>` and
`GET builds/<id>/receipt` -- role x endpoint over the Phase 4 principals
(only the owner's web session passes), `personal_only` for a firm
workspace, 404 for another workspace's build or call and for a trashed
build; no endpoint makes a model call itself (the run is the task's)."""

import pytest

from ai_core.models import ModelUsage
from apps.modules.workshop import services
from apps.modules.workshop.models import WorkshopBuild, WorkshopCall
from apps.modules.workshop.tests.conftest import BASE, MATRIX, new_build
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db


@pytest.fixture
def rows(owner, workspace):
    live = new_build(owner, workspace)
    done = WorkshopCall.objects.create(
        workspace=workspace,
        build=live,
        kind=WorkshopCall.Kind.BUILD,
        status=WorkshopCall.Status.SUCCEEDED,
        requested_by=owner,
        result_version=live.current_version,
    )
    trashed = new_build(owner, workspace)
    services.trash_build(build=trashed, actor=owner, channel=CHANNEL_WEB)
    return {"live": live, "call": done, "trashed": trashed}


ENDPOINTS = {
    "post-call": lambda c, r: c.post(
        f"{BASE}/calls",
        {"text": "dişliyi büyüt", "mode": "change", "build": str(r["live"].pk)},
        format="json",
    ),
    "get-call": lambda c, r: c.get(f"{BASE}/calls/{r['call'].pk}"),
    "receipt": lambda c, r: c.get(f"{BASE}/builds/{r['live'].pk}/receipt"),
}


def _state():
    return WorkshopCall.objects.count(), WorkshopBuild.all_objects.count()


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


def test_the_owner_bodies(owner, rows, web_client):
    client = web_client(owner)
    posted = client.post(
        f"{BASE}/calls",
        {"text": "dişliyi büyüt", "mode": "change", "build": str(rows["live"].pk)},
        format="json",
    )
    assert posted.status_code == 202
    call = posted.data["call"]
    assert (call["kind"], call["status"], call["base_version"]) == ("change", "pending", 1)
    stored = WorkshopCall.objects.get(pk=call["id"])
    assert stored.request_id  # the originating web request id
    busy = client.post(f"{BASE}/calls", {"text": "x", "mode": "new"}, format="json")
    assert (busy.status_code, busy.data["code"]) == (409, "workshop_busy")
    detail = client.get(f"{BASE}/calls/{rows['call'].pk}").data
    assert (detail["status"], detail["result_version"], detail["follow_up"]) == (
        "succeeded",
        1,
        None,
    )
    receipt = client.get(f"{BASE}/builds/{rows['live'].pk}/receipt")
    assert receipt["Content-Type"].startswith("application/json")
    assert receipt.data["total_usd"] == "0" and receipt.data["calls"] == []
    assert receipt.data["caps"]["build_usd"] == "1.5"


def test_bad_bodies(owner, rows, web_client):
    client = web_client(owner)
    for body in (
        {"text": "x", "mode": "sometimes"},
        {"mode": "new"},
        {"text": "x", "mode": "new", "build": "not-a-uuid"},
        {"text": "x", "mode": "new", "provider_class": "gpu"},
    ):
        response = client.post(f"{BASE}/calls", body, format="json")
        assert (response.status_code, response.data["code"]) == (400, "invalid")
    long = client.post(f"{BASE}/calls", {"text": "x" * 2001, "mode": "new"}, format="json")
    assert (long.status_code, long.data["code"]) == (400, "workshop_prompt_too_long")
    assert not WorkshopCall.objects.filter(status="pending").exists()


def test_a_firm_workspace_is_refused_personal_only(owner, firm, web_client):
    response = web_client(owner).post(
        f"{BASE}/calls?workspace={firm.pk}", {"text": "x", "mode": "new"}, format="json"
    )
    assert (response.status_code, response.data["reason"]) == (403, "personal_only")


def test_another_workspace_and_the_trash_are_not_found(
    owner, rows, web_client, member, member_workspace
):
    theirs = WorkshopBuild.objects.create(workspace=member_workspace, created_by=member)
    their_call = WorkshopCall.objects.create(
        workspace=member_workspace,
        build=theirs,
        kind="build",
        status="succeeded",
        requested_by=member,
    )
    trashed_call = WorkshopCall.objects.create(
        workspace=rows["trashed"].workspace,
        build=rows["trashed"],
        kind="build",
        status="succeeded",
        requested_by=owner,
    )
    client = web_client(owner)
    for response in (
        client.post(
            f"{BASE}/calls", {"text": "x", "mode": "change", "build": str(theirs.pk)}, format="json"
        ),
        client.post(
            f"{BASE}/calls",
            {"text": "x", "mode": "change", "build": str(rows["trashed"].pk)},
            format="json",
        ),
        client.get(f"{BASE}/calls/{their_call.pk}"),
        client.get(f"{BASE}/calls/{trashed_call.pk}"),
        client.get(f"{BASE}/builds/{theirs.pk}/receipt"),
        client.get(f"{BASE}/builds/{rows['trashed'].pk}/receipt"),
        client.post(
            f"{BASE}/calls?workspace={member_workspace.pk}",
            {"text": "x", "mode": "new"},
            format="json",
        ),
    ):
        assert response.status_code == 404
    assert not WorkshopCall.objects.filter(status="pending").exists()

"""Phase 7 D7, branch 1's own endpoints only: role x endpoint over the
Phase 4 principals, every PAT kind, a node secret and a node voice token
(only the owner's web session passes); a firm workspace is refused
`personal_only`; another workspace's build or version is a 404; a trashed
build is a 404 on every live path; the shelf reads make no model call.
(2a adds `tests/test_permissions_calls.py`, 2b `test_permissions_export.py`.)"""

import pytest

from ai_core.models import ModelUsage
from apps.modules.workshop.models import WorkshopBuild, WorkshopVersion
from apps.modules.workshop.tests.conftest import BASE, MATRIX, in_flight_call, new_build
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db


@pytest.fixture
def rows(owner, workspace):
    from apps.modules.workshop import services

    live = new_build(owner, workspace, versions=2, on_shelf=True)
    trashed = new_build(owner, workspace)
    services.trash_build(build=trashed, actor=owner, channel=CHANNEL_WEB)
    return {"live": live, "trashed": trashed}


ENDPOINTS = {
    "status": lambda c, r: c.get(f"{BASE}/status"),
    "list": lambda c, r: c.get(f"{BASE}/builds"),
    "shelf": lambda c, r: c.get(f"{BASE}/builds?shelf=1"),
    "trash-list": lambda c, r: c.get(f"{BASE}/builds/trash"),
    "detail": lambda c, r: c.get(f"{BASE}/builds/{r['live'].pk}"),
    "patch": lambda c, r: c.patch(
        f"{BASE}/builds/{r['live'].pk}", {"title": "Masa saati"}, format="json"
    ),
    "versions": lambda c, r: c.get(f"{BASE}/builds/{r['live'].pk}/versions"),
    "version": lambda c, r: c.get(f"{BASE}/builds/{r['live'].pk}/versions/1"),
    "revert": lambda c, r: c.post(f"{BASE}/builds/{r['live'].pk}/versions/1/revert"),
    "trash": lambda c, r: c.post(f"{BASE}/builds/{r['live'].pk}/trash"),
    "restore": lambda c, r: c.post(f"{BASE}/builds/{r['trashed'].pk}/restore"),
}


def _state():
    builds = sorted(
        WorkshopBuild.all_objects.values_list(
            "pk", "title", "on_shelf", "deleted_at", "current_version"
        ),
        key=str,
    )
    return builds, WorkshopVersion.objects.count()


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


def test_a_firm_workspace_is_refused_personal_only(owner, firm, web_client):
    client = web_client(owner)
    for path in ("status", "builds", "builds/trash"):
        response = client.get(f"{BASE}/{path}?workspace={firm.pk}")
        assert response.status_code == 403
        assert (response.data["code"], response.data["reason"]) == (
            "permission_denied",
            "personal_only",
        )


def test_another_workspace_is_not_found(owner, web_client, member, member_workspace):
    theirs = WorkshopBuild.objects.create(workspace=member_workspace, created_by=member)
    client = web_client(owner)
    for response in (
        client.get(f"{BASE}/builds/{theirs.pk}"),
        client.patch(f"{BASE}/builds/{theirs.pk}", {"title": "x"}, format="json"),
        client.get(f"{BASE}/builds/{theirs.pk}/versions"),
        client.get(f"{BASE}/builds/{theirs.pk}/versions/1"),
        client.post(f"{BASE}/builds/{theirs.pk}/versions/1/revert"),
        client.post(f"{BASE}/builds/{theirs.pk}/trash"),
        client.post(f"{BASE}/builds/{theirs.pk}/restore"),
        client.get(f"{BASE}/status?workspace={member_workspace.pk}"),
        client.get(f"{BASE}/builds?workspace={member_workspace.pk}"),
    ):
        assert response.status_code == 404
    theirs.refresh_from_db()
    assert theirs.deleted_at is None and theirs.title != "x"
    assert client.get(f"{BASE}/builds").data["builds"] == []


def test_a_trashed_build_is_not_found_on_live_paths(owner, rows, web_client):
    client = web_client(owner)
    pk = rows["trashed"].pk
    for response in (
        client.get(f"{BASE}/builds/{pk}"),
        client.patch(f"{BASE}/builds/{pk}", {"on_shelf": True}, format="json"),
        client.get(f"{BASE}/builds/{pk}/versions"),
        client.get(f"{BASE}/builds/{pk}/versions/1"),
        client.post(f"{BASE}/builds/{pk}/versions/1/revert"),
        client.post(f"{BASE}/builds/{pk}/trash"),
    ):
        assert response.status_code == 404
    assert client.post(f"{BASE}/builds/{rows['live'].pk}/restore").status_code == 404
    trash = client.get(f"{BASE}/builds/trash").data["builds"]
    assert [row["id"] for row in trash] == [str(pk)]
    assert trash[0]["purge_at"]


def test_no_delete_and_no_create_here(owner, rows, web_client):
    client = web_client(owner)
    assert client.delete(f"{BASE}/builds/{rows['live'].pk}").status_code == 405
    assert client.post(f"{BASE}/builds", {}, format="json").status_code == 405


def test_shelf_open_and_revert_make_no_model_call(owner, rows, web_client):
    client = web_client(owner)
    shelf = client.get(f"{BASE}/builds?shelf=1").data
    assert [row["id"] for row in shelf["builds"]] == [str(rows["live"].pk)]
    detail = client.get(f"{BASE}/builds/{rows['live'].pk}").data
    assert detail["current_version"]["number"] == 2 and detail["version_count"] == 2
    versions = client.get(f"{BASE}/builds/{rows['live'].pk}/versions").data
    assert [v["number"] for v in versions["versions"]] == [1, 2]
    assert "spec" not in versions["versions"][0]
    spec = client.get(f"{BASE}/builds/{rows['live'].pk}/versions/1")
    assert spec["Content-Type"].startswith("application/json")
    assert spec.data["spec"]["schema"] == "friday.workshop/v1"
    reverted = client.post(f"{BASE}/builds/{rows['live'].pk}/versions/1/revert")
    assert reverted.status_code == 201
    assert reverted.data["version"]["origin"] == "revert"
    assert reverted.data["version"]["parent_number"] == 1
    again = client.post(f"{BASE}/builds/{rows['live'].pk}/versions/3/revert")
    assert (again.status_code, again.data["code"]) == (400, "workshop_no_change")
    missing = client.post(f"{BASE}/builds/{rows['live'].pk}/versions/9/revert")
    assert missing.status_code == 404
    assert not ModelUsage.objects.exists()


def test_patch_and_status_bodies(owner, workspace, rows, web_client):
    client = web_client(owner)
    bad = client.patch(f"{BASE}/builds/{rows['live'].pk}", {"title": " x"}, format="json")
    assert (bad.status_code, bad.data["code"]) == (400, "invalid")
    bad = client.patch(f"{BASE}/builds/{rows['live'].pk}", {"provider_class": "gpu"}, format="json")
    assert bad.status_code == 400
    ok = client.patch(
        f"{BASE}/builds/{rows['live'].pk}",
        {"on_shelf": False, "provider_class": "local"},
        format="json",
    )
    assert (ok.data["on_shelf"], ok.data["provider_class"]) == (False, "local")
    in_flight_call(rows["live"], owner)
    status = client.get(f"{BASE}/status").data
    assert status["enabled"] is True and status["workspace"] == str(workspace.pk)
    assert status["caps"]["build_usd"] == "1.5" and status["caps"]["calls_per_day"] == 60
    assert status["in_flight_call"]["build"] == str(rows["live"].pk)
    assert status["calls_today"] == 1 and status["today_spent_usd"] == "0"
    busy = client.post(f"{BASE}/builds/{rows['live'].pk}/trash")
    assert (busy.status_code, busy.data["code"]) == (409, "workshop_busy")


def test_lists_are_paged_by_fifty(owner, workspace, web_client):
    for _ in range(51):
        WorkshopBuild.objects.create(workspace=workspace, created_by=owner)
    client = web_client(owner)
    first = client.get(f"{BASE}/builds").data
    assert len(first["builds"]) == 50 and first["has_next"] is True
    second = client.get(f"{BASE}/builds?page=2").data
    assert len(second["builds"]) == 1 and second["has_next"] is False
    assert client.get(f"{BASE}/builds?page=0").status_code == 400
    assert first["builds"][0]["unfinished"] is True

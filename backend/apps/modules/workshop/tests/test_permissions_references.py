"""Phase 7b D13, branch 3's endpoints: `POST references`, `GET references`,
`GET references/trash`, `GET references/<id>/image`,
`POST references/<id>/trash` / `restore` -- role x endpoint over the Phase 4
principals (only the owner's web session passes), `personal_only` for a
firm workspace, 404 for another workspace's picture; no endpoint makes a
model call or a Workshop call, and a refused request changes nothing."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from ai_core.models import ModelUsage
from apps.modules.workshop import references
from apps.modules.workshop.models import WorkshopCall, WorkshopReference
from apps.modules.workshop.tests.conftest import BASE, MATRIX
from apps.modules.workshop.tests.reference_helpers import add, clean_png
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db
URL = f"{BASE}/references"


def _file():
    return SimpleUploadedFile("p.png", clean_png(), content_type="image/png")


@pytest.fixture
def rows(owner, workspace):
    live = add(owner, workspace)
    trashed = add(owner, workspace)
    references.trash_reference(reference=trashed, actor=owner, channel=CHANNEL_WEB)
    return {"live": live, "trashed": trashed}


ENDPOINTS = {
    "upload": lambda c, r: c.post(URL, {"image": _file()}, format="multipart"),
    "list": lambda c, r: c.get(URL),
    "trash-list": lambda c, r: c.get(f"{URL}/trash"),
    "image": lambda c, r: c.get(f"{URL}/{r['live'].pk}/image"),
    "trash": lambda c, r: c.post(f"{URL}/{r['live'].pk}/trash"),
    "restore": lambda c, r: c.post(f"{URL}/{r['trashed'].pk}/restore"),
}


def _state():
    return list(
        WorkshopReference.all_objects.order_by("pk").values_list("pk", "deleted_at", "build_id")
    )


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


def test_a_firm_workspace_is_refused_personal_only(owner, firm, rows, web_client):
    client = web_client(owner)
    query = f"?workspace={firm.pk}"
    for response in (
        client.post(URL + query, {"image": _file()}, format="multipart"),
        client.get(URL + query),
        client.get(f"{URL}/trash{query}"),
        client.post(f"{URL}/{rows['live'].pk}/trash{query}"),
        client.post(f"{URL}/{rows['trashed'].pk}/restore{query}"),
    ):
        assert (response.status_code, response.data["reason"]) == (403, "personal_only")
    assert WorkshopReference.all_objects.count() == 2


def test_another_workspace_is_not_found(owner, workspace, member, member_workspace, web_client):
    theirs = WorkshopReference.objects.create(
        workspace=member_workspace,
        created_by=member,
        image=clean_png(),
        content_type="image/png",
        width=64,
        height=48,
        size=len(clean_png()),
        sha256="0" * 64,
    )
    client = web_client(owner)
    assert client.get(f"{URL}/{theirs.pk}/image").status_code == 404
    assert client.post(f"{URL}/{theirs.pk}/trash").status_code == 404
    assert client.post(f"{URL}/{theirs.pk}/restore").status_code == 404
    assert client.get(f"{URL}?workspace={member_workspace.pk}").status_code == 404
    assert client.get(URL).data["references"] == []
    theirs.refresh_from_db()
    assert theirs.deleted_at is None

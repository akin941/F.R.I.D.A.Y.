"""Phase 7b D13, branch 5's endpoints: `POST builds/<id>/versions/<n>/finish`,
`GET builds/<id>/finishes` and `POST references/from-media` -- role x
endpoint over the Phase 4 principals (only the owner's web session passes:
`media.services.store_reference` and `read_owned_image` take no channel, so
these views enforce IsWebChannel + IsOwner themselves), `personal_only` for a
firm workspace, 404 for another workspace's build or image; a refused
request stores no reference, creates no card and makes no model call."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from ai_core.models import ModelUsage
from approvals.models import ApprovalRequest
from apps.modules.workshop.models import (
    WorkshopBuild,
    WorkshopFinish,
    WorkshopReference,
    WorkshopVersion,
)
from apps.modules.workshop.tests.conftest import BASE, MATRIX, make_spec, new_build
from apps.modules.workshop.tests.finish_helpers import image_row, snapshot
from media.models import ImageReference
from media.tests.conftest import store_image

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fake_images(settings, db):
    settings.AI_FAKE_PROVIDER = True
    return image_row()


@pytest.fixture
def rows(owner, workspace):
    return {"build": new_build(owner, workspace), "image": store_image(workspace, owner)}


def _snapshot():
    return SimpleUploadedFile("s.png", snapshot(), content_type="image/png")


ENDPOINTS = {
    "finish": lambda c, r, q="": c.post(
        f"{BASE}/builds/{r['build'].pk}/versions/1/finish{q}",
        {"snapshot": _snapshot(), "style": "studio"},
        format="multipart",
    ),
    "finishes": lambda c, r, q="": c.get(f"{BASE}/builds/{r['build'].pk}/finishes{q}"),
    "from-media": lambda c, r, q="": c.post(
        f"{BASE}/references/from-media{q}", {"image_id": str(r["image"].pk)}, format="json"
    ),
}


def _state():
    return (
        ImageReference.all_objects.count(),
        WorkshopFinish.objects.count(),
        WorkshopReference.all_objects.count(),
        ApprovalRequest.objects.count(),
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


def test_a_firm_workspace_is_refused_personal_only(owner, firm, rows, web_client):
    before = _state()
    client = web_client(owner)
    for endpoint in ENDPOINTS.values():
        response = endpoint(client, rows, f"?workspace={firm.pk}")
        assert (response.status_code, response.data["reason"]) == (403, "personal_only")
    assert _state() == before


def test_another_workspace_is_not_found(owner, member, member_workspace, web_client):
    # The member is no installation owner: their build is written directly.
    build = WorkshopBuild.objects.create(workspace=member_workspace, created_by=member)
    WorkshopVersion.objects.create(
        workspace=member_workspace,
        build=build,
        number=1,
        spec=make_spec(),
        spec_sha256="0" * 64,
        origin=WorkshopVersion.Origin.BUILD,
        part_count=1,
        triangle_count=12,
    )
    theirs = {
        "build": build,
        "image": store_image(member_workspace, member),
    }
    before = _state()
    client = web_client(owner)
    for endpoint in ENDPOINTS.values():
        assert endpoint(client, theirs).status_code == 404
    for endpoint in ENDPOINTS.values():
        assert endpoint(client, theirs, f"?workspace={member_workspace.pk}").status_code == 404
    assert _state() == before


def test_the_member_cannot_reach_the_owners_rows(member, rows, web_client):
    before = _state()
    client = web_client(member)
    for endpoint in ENDPOINTS.values():
        assert endpoint(client, rows).status_code == 403
    assert _state() == before

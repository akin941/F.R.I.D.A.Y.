"""Phase 7 D7, branch 2b's endpoints: the mesh, `export.stl` and
`export.json`, role x endpoint over the Phase 4 principals (every PAT kind,
a node secret, a node voice token, a member, a firm member, an agent,
anonymous: only the owner's web session passes); another workspace's
build or version is a 404; a trashed build is a 404; none of them makes a
model call or writes anything but the export audit row."""

import pytest
from django.core.cache import cache

from ai_core.models import ModelUsage
from apps.modules.workshop import services
from apps.modules.workshop.models import WorkshopBuild, WorkshopVersion
from apps.modules.workshop.tests.conftest import BASE, MATRIX, clock_spec, new_build
from audit.models import AuditLog
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _empty_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def rows(owner, workspace):
    live = new_build(owner, workspace, versions=2, on_shelf=True)
    trashed = new_build(owner, workspace)
    services.trash_build(build=trashed, actor=owner, channel=CHANNEL_WEB)
    return {"live": live, "trashed": trashed}


TAILS = ("mesh", "export.stl", "export.json")


def _url(build_id, number, tail):
    return f"{BASE}/builds/{build_id}/versions/{number}/{tail}"


def _state():
    builds = sorted(
        WorkshopBuild.all_objects.values_list("pk", "title", "on_shelf", "deleted_at"), key=str
    )
    return builds, WorkshopVersion.objects.count()


@pytest.mark.parametrize("tail", TAILS)
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, rows, tail, principal, expected):
    before = _state()
    response = principals(principal).get(_url(rows["live"].pk, 2, tail))
    if expected == 200:
        assert response.status_code == 200, getattr(response, "content", b"")[:300]
    else:
        assert response.status_code == expected, (tail, principal)
        assert not AuditLog.objects.filter(action="workshop.exported").exists()
    assert _state() == before
    assert not ModelUsage.objects.exists()


@pytest.mark.parametrize("tail", TAILS)
def test_writes_are_refused(owner, rows, web_client, tail):
    client = web_client(owner)
    url = _url(rows["live"].pk, 1, tail)
    for response in (client.post(url), client.put(url), client.patch(url), client.delete(url)):
        assert response.status_code == 405


def test_another_workspace_is_not_found(owner, web_client, member, member_workspace):
    theirs = WorkshopBuild.objects.create(workspace=member_workspace, created_by=member)
    services.create_build_version(build=theirs, spec=clock_spec())
    client = web_client(owner)
    for tail in TAILS:
        assert client.get(_url(theirs.pk, 1, tail)).status_code == 404
    # The member sees their own build only as a 403 (not the owner).
    assert web_client(member).get(_url(theirs.pk, 1, "mesh")).status_code == 403
    assert not AuditLog.objects.filter(action="workshop.exported").exists()


def test_a_trashed_build_is_not_found(owner, rows, web_client):
    client = web_client(owner)
    for tail in TAILS:
        assert client.get(_url(rows["trashed"].pk, 1, tail)).status_code == 404
    services.restore_build(build=rows["trashed"], actor=owner, channel=CHANNEL_WEB)
    for tail in TAILS:
        assert client.get(_url(rows["trashed"].pk, 1, tail)).status_code == 200


def test_shelf_open_mesh_and_export_make_no_model_call(owner, rows, web_client):
    client = web_client(owner)
    build = rows["live"]
    assert client.get(f"{BASE}/builds?shelf=1").status_code == 200
    assert client.get(f"{BASE}/builds/{build.pk}").status_code == 200
    for number in (1, 2):
        for tail in TAILS:
            assert client.get(_url(build.pk, number, tail)).status_code == 200
    assert not ModelUsage.objects.exists()
    exported = AuditLog.objects.filter(action="workshop.exported")
    assert sorted((row.metadata["format"], row.metadata["number"]) for row in exported) == [
        ("json", 1),
        ("json", 2),
        ("stl", 1),
        ("stl", 2),
    ]

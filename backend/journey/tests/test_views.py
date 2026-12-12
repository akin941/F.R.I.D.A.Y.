"""Phase 18 D7: role x endpoint for every `/api/v1/journey` endpoint over
the web principals, every PAT kind, a node secret and a node voice token
(only the owner's web session); refusals change nothing; a firm workspace
is refused; another workspace's item is a 404; there is no delete and no
bulk endpoint."""

import pytest

from intents.models import StandingIntent
from journey.tests.conftest import BASE, MATRIX, make_memory
from memory.models import Memory, MemoryFact
from skills.models import InstructionSkill

pytestmark = pytest.mark.django_db


def _state():
    return (
        sorted(
            StandingIntent.all_objects.values_list("pk", "status", "label", "deleted_at"), key=str
        ),
        sorted(Memory.objects.values_list("pk", "status", "title"), key=str),
        sorted(MemoryFact.all_objects.values_list("pk", "status", "deleted_at"), key=str),
        sorted(InstructionSkill.objects.values_list("pk", "status"), key=str),
    )


def _version(skill):
    return skill.current_version_id


ENDPOINTS = {
    "list": lambda c, r: c.get(BASE),
    "list-kind": lambda c, r: c.get(f"{BASE}?kind=memory&q=kahve"),
    "detail-memory": lambda c, r: c.get(f"{BASE}/memory/{r['memory'].pk}"),
    "edit-memory": lambda c, r: c.patch(
        f"{BASE}/memory/{r['memory'].pk}", {"title": "Yeni başlık"}, format="json"
    ),
    "edit-fact": lambda c, r: c.patch(
        f"{BASE}/fact/{r['fact'].pk}", {"statement": "API Hetzner'de duruyor"}, format="json"
    ),
    "edit-intent": lambda c, r: c.patch(
        f"{BASE}/intent/{r['intent'].pk}", {"label": "Yeni etiket"}, format="json"
    ),
    "forget-skill": lambda c, r: c.post(f"{BASE}/skill/{_version(r['skill'])}/forget"),
    "forget-memory": lambda c, r: c.post(f"{BASE}/memory/{r['memory'].pk}/forget"),
    "forget-fact": lambda c, r: c.post(f"{BASE}/fact/{r['fact'].pk}/forget"),
    "forget-intent": lambda c, r: c.post(f"{BASE}/intent/{r['intent'].pk}/forget"),
    "restore-intent": lambda c, r: c.post(f"{BASE}/intent/{r['trashed_intent'].pk}/restore"),
}


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, items, endpoint, principal, expected):
    before = _state()
    response = ENDPOINTS[endpoint](principals(principal), items)
    if expected == 200:
        assert response.status_code == 200, response.content
    else:
        assert response.status_code == expected, response.content
        assert _state() == before


@pytest.mark.parametrize("action", ["forget", "restore"])
def test_restore_endpoints_follow_the_matrix_too(principals, items, owner, action):
    """`restore` on each kind for a refused principal changes nothing."""
    for principal, expected in MATRIX:
        if expected == 200:
            continue
        before = _state()
        client = principals(principal)
        for kind, row_id in (
            ("memory", items["memory"].pk),
            ("fact", items["fact"].pk),
            ("skill", _version(items["skill"])),
        ):
            response = client.post(f"{BASE}/{kind}/{row_id}/{action}")
            assert response.status_code == expected, (principal, kind, response.content)
        assert _state() == before


def test_a_firm_workspace_is_refused(owner, firm, web_client):
    response = web_client(owner).get(f"{BASE}?workspace={firm.pk}")
    assert response.status_code == 403, response.content
    assert response.data["code"] == "journey.permission_denied"
    assert response.data["reason"] == "personal_only"


def test_another_workspace_is_not_found(owner, web_client, member, member_workspace, items):
    theirs = make_memory(member_workspace, member, title="Onların hafızası")
    client = web_client(owner)
    assert client.get(f"{BASE}/memory/{theirs.pk}").status_code == 404
    assert client.post(f"{BASE}/memory/{theirs.pk}/forget").status_code == 404
    assert client.get(f"{BASE}?workspace={member_workspace.pk}").status_code == 404
    theirs.refresh_from_db()
    assert theirs.status == Memory.Status.APPROVED
    # ...and the member's own journey never lists the owner's items.
    listing = web_client(member).get(BASE)
    assert listing.status_code == 403  # a non-owner is refused outright


def test_no_delete_and_no_bulk(owner, items, web_client):
    client = web_client(owner)
    assert client.delete(f"{BASE}/memory/{items['memory'].pk}").status_code == 405
    assert client.post(BASE, {}, format="json").status_code == 405
    assert client.post(f"{BASE}/memory/forget", {}, format="json").status_code == 404


def test_unknown_kind_and_cursor_are_refused(owner, items, web_client):
    client = web_client(owner)
    bad_kind = client.get(f"{BASE}?kind=task")
    assert bad_kind.status_code == 400 and bad_kind.data["reason"] == "kind_invalid"
    bad_cursor = client.get(f"{BASE}?before=yesterday")
    assert bad_cursor.status_code == 400 and bad_cursor.data["reason"] == "cursor_invalid"
    assert client.get(f"{BASE}/task/{items['memory'].pk}").status_code == 404


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-02-30T10:00:00+00:00",  # well-formed, impossible day
        "2026-13-45T25:61:00+00:00",  # well-formed, impossible everything
        "0001-01-01T00:00:00+23:59",  # underflows at the UTC conversion
        "9999-12-31T23:59:59-23:59",  # overflows at the UTC conversion
        "2026-12-05T10:00:00",  # naive
    ],
)
def test_an_impossible_cursor_is_a_400_never_a_500(owner, items, web_client, stamp):
    from urllib.parse import quote

    cursor = quote(f"{stamp}|memory|{items['memory'].pk}")
    response = web_client(owner).get(f"{BASE}?before={cursor}")
    assert response.status_code == 400, response.content
    assert response.data["code"] == "journey.invalid"
    assert response.data["reason"] == "cursor_invalid"


def test_a_cursor_with_an_offset_is_normalised(owner, items, web_client):
    from urllib.parse import quote

    cursor = quote(f"2999-01-01T03:00:00+03:00|memory|{items['memory'].pk}")
    response = web_client(owner).get(f"{BASE}?before={cursor}")
    assert response.status_code == 200 and len(response.data["items"]) == 5

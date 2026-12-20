"""Cursor paging of `GET /api/v1/approvals/requests` (`approvals.paging`):
the opt-in contract, boundaries, a stable walk while rows arrive or are
decided, bad parameters, and role x endpoint with paging on."""

import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.authentication import hash_token
from accounts.models import PersonalAccessToken
from accounts.services import register_user
from approvals.models import ApprovalRequest
from approvals.paging import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, encode_cursor
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

URL = "/api/v1/approvals/requests"
ACTIVITY_URL = "/api/v1/activity/summary"
PASSWORD = "Str0ngDevPass!42"
Status = ApprovalRequest.Status

_TOOL = SimpleNamespace(
    gated=True,
    describe_execution=None,
    describe_request=lambda request: {"kind": "test", "id": str(request.id)},
)


@pytest.fixture(autouse=True)
def _resolve_tool():
    with mock.patch("approvals.services._resolve_tool", lambda name: _TOOL):
        yield


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password=PASSWORD, name="Owner")
    user.is_owner = True
    user.save(update_fields=["is_owner"])
    return user


@pytest.fixture
def personal(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture
def firm(owner):
    firm = Workspace.objects.create(name="Firma", owner=owner, type=Workspace.Type.COMPANY)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    return firm


@pytest.fixture
def stranger_workspace():
    stranger = register_user(email="stranger@test.dev", password=PASSWORD, name="Stranger")
    return Workspace.objects.get(owner=stranger)


def make(workspace, count=1, *, age=0, same_instant=False, **fields):
    """`count` rows, newest first, the newest `age` seconds old."""
    now = timezone.now()
    rows = ApprovalRequest.objects.bulk_create(
        ApprovalRequest(workspace=workspace, tool_name="some_tool", **fields) for _ in range(count)
    )
    for index, row in enumerate(rows):
        row.created_at = now - timedelta(seconds=age + (0 if same_instant else index))
    ApprovalRequest.objects.bulk_update(rows, ["created_at"])
    return rows


def pks(rows):
    return [str(row["id"] if isinstance(row, dict) else row.pk) for row in rows]


def get_page(client, **params):
    response = client.get(URL, {"scope": "all", **params})
    assert response.status_code == 200, response.content
    body = response.json()
    assert set(body) == {"results", "next_cursor", "count"}
    return body


def walk(client, between=None, **params):
    """Every row of every page; `between()` runs after each page."""
    seen, cursor = [], None
    for _ in range(50):
        body = get_page(client, **params, **({"before": cursor} if cursor else {}))
        seen += pks(body["results"])
        cursor = body["next_cursor"]
        if cursor is None:
            return seen
        if between is not None:
            between()
    raise AssertionError("the walk never ended")


def pat_client(user, workspace):
    raw = f"jpat_paging-{workspace.id.hex}"
    PersonalAccessToken.objects.create(
        user=user, workspace=workspace, name="cli", token_hash=hash_token(raw)
    )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return client


def member(workspace, role, email):
    user = register_user(email=email, password=PASSWORD, name=role)
    WorkspaceMember.objects.create(workspace=workspace, user=user, role=role)
    return user


# --- the opt-in contract ---


@pytest.mark.parametrize("params", [{}, {"limit": ""}, {"before": ""}])
def test_no_paging_parameter_still_returns_every_row(owner, personal, web_client, params):
    rows = make(personal, MAX_PAGE_SIZE + 1)
    for scope in ("all", "workspace"):
        body = (
            web_client(owner)
            .get(URL, {"scope": scope, "workspace": str(personal.id), **params})
            .json()
        )
        assert isinstance(body, list)
        assert pks(body) == pks(rows)


def test_a_page_row_is_the_same_as_an_unpaged_row(owner, personal, web_client):
    make(personal)
    client = web_client(owner)
    unpaged = client.get(URL, {"scope": "all"}).json()
    assert get_page(client, limit=1)["results"] == unpaged


def test_before_alone_uses_the_default_page_size(owner, personal, web_client):
    rows = make(personal, DEFAULT_PAGE_SIZE + 2)
    body = get_page(web_client(owner), before=encode_cursor(rows[0]))
    assert pks(body["results"]) == pks(rows[1 : DEFAULT_PAGE_SIZE + 1])
    assert body["next_cursor"] is not None


@pytest.mark.parametrize("total,pages", [(0, [0]), (2, [2]), (3, [3]), (4, [3, 1]), (6, [3, 3])])
def test_page_boundaries(owner, personal, web_client, total, pages):
    make(personal, total)
    sizes, cursor = [], None
    while True:
        body = get_page(web_client(owner), limit=3, **({"before": cursor} if cursor else {}))
        sizes.append(len(body["results"]))
        assert body["count"] == total
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert sizes == pages


def test_the_largest_limit_is_allowed(owner, personal, web_client):
    make(personal, MAX_PAGE_SIZE + 1)
    assert len(get_page(web_client(owner), limit=MAX_PAGE_SIZE)["results"]) == MAX_PAGE_SIZE


# --- stable order ---


def test_rows_of_one_instant_are_neither_skipped_nor_repeated(owner, personal, firm, web_client):
    rows = make(personal, 4, same_instant=True)
    ApprovalRequest.objects.filter(pk__in=[r.pk for r in rows[:2]]).update(workspace=firm)
    expected = sorted(pks(rows), reverse=True)
    assert walk(web_client(owner), limit=1) == expected


def test_microseconds_survive_the_cursor(owner, personal, web_client):
    rows = make(personal, 3)
    base = timezone.now().replace(microsecond=999_999)
    for index, row in enumerate(rows):
        row.created_at = base - timedelta(microseconds=index)
    ApprovalRequest.objects.bulk_update(rows, ["created_at"])
    assert walk(web_client(owner), limit=1) == pks(rows)


def test_requests_arriving_between_pages_skip_and_repeat_nothing(owner, personal, web_client):
    rows = make(personal, 7, age=60)
    seen = walk(web_client(owner), between=lambda: make(personal), limit=2)
    assert seen == pks(rows)


def test_a_decision_between_pages_moves_no_row(owner, personal, web_client):
    rows = make(personal, 6)

    def decide():
        # One row already shown, the row the cursor points at, one to come.
        ApprovalRequest.objects.filter(pk__in=[rows[0].pk, rows[1].pk, rows[4].pk]).update(
            status=Status.APPROVED, updated_at=timezone.now()
        )

    assert walk(web_client(owner), between=decide, limit=2) == pks(rows)


def test_the_pending_walk_keeps_every_still_pending_row(owner, personal, web_client):
    rows = make(personal, 6)

    def decide():
        ApprovalRequest.objects.filter(pk__in=[rows[1].pk, rows[3].pk]).update(
            status=Status.REJECTED
        )

    seen = walk(web_client(owner), between=decide, limit=2, status="pending")
    assert seen == pks([rows[0], rows[1], rows[2], rows[4], rows[5]])


def test_a_cursor_of_a_deleted_row_still_works(owner, personal, web_client):
    rows = make(personal, 3)
    cursor = get_page(web_client(owner), limit=1)["next_cursor"]
    rows[0].delete()
    assert pks(get_page(web_client(owner), before=cursor)["results"]) == pks(rows[1:])


# --- no pending request is hidden or uncounted ---


def test_old_decisions_never_push_a_pending_request_off_its_first_page(owner, personal, web_client):
    make(personal, 5, status=Status.APPROVED)
    (waiting,) = make(personal, age=600)
    body = get_page(web_client(owner), limit=2, status="pending")
    assert pks(body["results"]) == [str(waiting.pk)]
    assert body["count"] == 1


def test_decided_is_every_status_but_pending(owner, personal, web_client):
    make(personal, 2)
    decided = [
        make(personal, age=age, status=value)[0]
        for age, value in ((10, Status.APPROVED), (20, Status.REJECTED), (30, Status.EXPIRED))
    ]
    client = web_client(owner)
    assert walk(client, limit=2, status="decided") == pks(decided)
    assert get_page(client, limit=1, status="decided")["count"] == 3
    # And without paging.
    assert pks(client.get(URL, {"scope": "all", "status": "decided"}).json()) == pks(decided)


def test_count_and_badge_cover_more_than_one_page_of_pending(owner, personal, firm, web_client):
    make(personal, MAX_PAGE_SIZE + 5)
    make(firm, 3)
    make(personal, 2, status=Status.APPROVED)
    client = web_client(owner)
    total = MAX_PAGE_SIZE + 8
    body = get_page(client, limit=MAX_PAGE_SIZE, status="pending")
    assert body["count"] == total
    assert len(walk(client, limit=MAX_PAGE_SIZE, status="pending")) == total
    summary = client.get(ACTIVITY_URL)
    assert summary.status_code == 200
    assert summary.json()["totals"]["pending_approvals"] == total


def test_count_follows_the_filters_and_not_the_cursor(owner, personal, firm, web_client):
    make(personal, 4)
    make(firm, 3, origin=ApprovalRequest.Origin.AGENT)
    client = web_client(owner)
    body = get_page(client, limit=2, origin="agent")
    assert body["count"] == 3
    assert get_page(client, limit=2, origin="agent", before=body["next_cursor"])["count"] == 3
    assert get_page(client, limit=2, workspace=str(personal.id))["count"] == 4


# --- bad parameters ---


@pytest.mark.parametrize(
    "params",
    [
        *({"limit": value} for value in ("0", "-1", "101", "9" * 5000, "1.5", "x", " 5", "٣", "²")),
        *(
            {"before": value}
            for value in (
                "x",
                ".",
                "1.",
                "1.nope",
                f".{uuid.uuid4()}",
                f"-1.{uuid.uuid4()}",
                f"1e3.{uuid.uuid4()}",
                f"٣.{uuid.uuid4()}",
                f"{'9' * 18}.{uuid.uuid4()}",
                f"{'9' * 5000}.{uuid.uuid4()}",
                f"{uuid.uuid4()}",
                "1\x00.2",
            )
        ),
        {"limit": "5", "before": "x"},
        {"limit": "0", "before": f"1.{uuid.uuid4()}"},
    ],
)
def test_bad_paging_parameters_are_400(owner, personal, web_client, params):
    make(personal)
    for scope in ("all", "workspace"):
        response = web_client(owner).get(
            URL, {"scope": scope, "workspace": str(personal.id), **params}
        )
        assert response.status_code == 400
        assert response.json()["code"] == "invalid"


# --- role x endpoint, scope ---


def test_another_workspaces_cursor_reveals_nothing(owner, personal, stranger_workspace, web_client):
    mine = make(personal, 3)
    (theirs,) = make(stranger_workspace, age=1)
    ApprovalRequest.objects.filter(pk=theirs.pk).update(created_at=mine[1].created_at)
    theirs.refresh_from_db()
    client = web_client(owner)

    cursor = encode_cursor(theirs)
    real = get_page(client, before=cursor, limit=10)
    theirs.delete()
    after = get_page(client, before=cursor, limit=10)

    # Only the caller's rows, and no sign of whether that row exists.
    assert set(pks(real["results"])) <= set(pks(mine))
    assert real == after
    assert real["count"] == 3


def test_workspace_scope_pages_only_that_workspace(owner, personal, firm, web_client):
    mine = make(personal, 3)
    other = make(firm, 3)
    body = get_page(
        web_client(owner),
        scope="workspace",
        workspace=str(personal.id),
        before=encode_cursor(other[0]),
        limit=10,
    )
    assert set(pks(body["results"])) <= set(pks(mine))
    assert body["count"] == 3


def test_a_foreign_workspace_is_404_with_paging(owner, stranger_workspace, web_client):
    (theirs,) = make(stranger_workspace)
    for scope in ("all", "workspace"):
        response = web_client(owner).get(
            URL,
            {
                "scope": scope,
                "workspace": str(stranger_workspace.id),
                "limit": 5,
                "before": encode_cursor(theirs),
            },
        )
        assert response.status_code == 404
        assert response.json() == {"code": "not_found"}


@pytest.mark.parametrize("role", list(WorkspaceMember.Role.values))
def test_every_member_role_pages_its_memberships_only(personal, firm, web_client, role):
    rows = make(firm, 3)
    make(personal, 2)
    user = member(firm, role, "member@test.dev")
    client = web_client(user)
    assert walk(client, limit=2) == pks(rows)
    body = get_page(client, limit=2)
    assert body["count"] == 3
    curator = role in (WorkspaceMember.Role.OWNER, WorkspaceMember.Role.ADMIN)
    assert all((row["display_summary"] is not None) == curator for row in body["results"])


def test_pat_pages_only_its_bound_workspace(owner, personal, firm):
    mine = make(personal, 3)
    other = make(firm, 3)
    client = pat_client(owner, personal)
    assert walk(client, limit=2) == pks(mine)
    body = get_page(client, limit=10, workspace=str(firm.id), before=encode_cursor(other[0]))
    assert set(pks(body["results"])) <= set(pks(mine))
    assert body["count"] == 3
    assert all(row["display_summary"] is None for row in body["results"])


def test_agent_account_is_refused_scope_all_with_paging(personal, web_client):
    agent = member(personal, WorkspaceMember.Role.ADMIN, "agent@test.dev")
    agent.is_agent = True
    agent.save(update_fields=["is_agent"])
    for params in ({"limit": 5}, {"before": "x"}):
        response = web_client(agent).get(URL, {"scope": "all", **params})
        assert response.status_code == 403
        assert response.json()["code"] == "permission_denied"


def test_anonymous_is_401_with_paging():
    assert APIClient().get(URL, {"scope": "all", "limit": 5}).status_code == 401


# --- cost ---


def test_query_count_is_constant_in_page_size_and_depth(owner, personal, web_client):
    rows = make(personal, 30)
    client = web_client(owner)

    def queries(**params):
        with CaptureQueriesContext(connection) as captured:
            get_page(client, **params)
        return len(captured)

    queries(limit=1)  # warm any one-time cache
    one = queries(limit=1)
    assert queries(limit=25) == one
    assert queries(limit=5, before=encode_cursor(rows[20])) == one

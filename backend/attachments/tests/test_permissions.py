"""Phase 22 D10: role x endpoint. Only the owner's web session in their
personal workspace passes; a refused request changes nothing."""

import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from ai_core.models import ModelUsage
from attachments.models import Attachment
from attachments.tests.conftest import BASE, MATRIX, add, add_text, clean_png, trash
from knowledge.models import KnowledgeDocument

pytestmark = pytest.mark.django_db


def _post(client, query):
    file = SimpleUploadedFile("p.png", clean_png(), content_type="image/png")
    return client.post(f"{BASE}{query}", {"file": file}, format="multipart")


ENDPOINTS = {
    "status": lambda c, r, q: c.get(f"{BASE}/status{q}"),
    "list": lambda c, r, q: c.get(f"{BASE}{q}"),
    "trash-list": lambda c, r, q: c.get(f"{BASE}/trash{q}"),
    "upload": lambda c, r, q: _post(c, q),
    "image": lambda c, r, q: c.get(f"{BASE}/{r['live']}/image{q}"),
    "trash": lambda c, r, q: c.delete(f"{BASE}/{r['live']}{q}"),
    "restore": lambda c, r, q: c.post(f"{BASE}/{r['trashed']}/restore{q}"),
    "to-knowledge": lambda c, r, q: c.post(
        f"{BASE}/{r['document']}/to-knowledge{q}", {"title": "Not"}, format="json"
    ),
}
BY_ID = ("image", "trash", "restore", "to-knowledge")


@pytest.fixture
def rows(owner, workspace):
    return {
        "live": add(owner, workspace).pk,
        "trashed": trash(owner, add(owner, workspace)).pk,
        "document": add_text(owner, workspace).pk,
    }


def _state():
    return (
        list(Attachment.all_objects.order_by("pk").values_list("pk", "deleted_at")),
        KnowledgeDocument.all_objects.count(),
    )


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, rows, workspace, endpoint, principal, expected):
    before = _state()
    response = ENDPOINTS[endpoint](principals(principal), rows, f"?workspace={workspace.pk}")
    if expected == 200:
        assert 200 <= response.status_code < 300, getattr(response, "content", b"")[:300]
    else:
        assert response.status_code == expected
        assert _state() == before
    assert not ModelUsage.objects.exists()


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
def test_the_workspace_decides(
    owner, workspace, firm, other_workspace, rows, web_client, settings, endpoint
):
    call, client, before = ENDPOINTS[endpoint], web_client(owner), _state()

    def answer(query):
        response = call(client, rows, query)
        return response.status_code, response.json()["code"]

    assert answer(f"?workspace={firm.pk}") == (403, "attachment_personal_only")
    assert answer(f"?workspace={other_workspace.pk}") == (404, "attachment_not_found")
    assert answer(f"?workspace={uuid.uuid4()}") == (404, "attachment_not_found")
    assert answer("?workspace=x") == (404, "attachment_not_found")
    assert answer("") == (400, "invalid")  # always explicit
    settings.ATTACHMENTS_ENABLED = False
    assert answer(f"?workspace={workspace.pk}") == (404, "attachments_disabled")
    assert _state() == before


@pytest.mark.parametrize("endpoint", BY_ID)
def test_a_foreign_or_unknown_id_is_not_found(
    owner, workspace, other, other_workspace, web_client, endpoint
):
    theirs = Attachment.objects.create(
        workspace=other_workspace,
        created_by=other,
        kind="image",
        content_type="image/png",
        data=clean_png(),
        size=1,
        deleted_at="2026-12-01T00:00:00Z" if endpoint == "restore" else None,
    )
    before = _state()
    for target in (theirs.pk, uuid.uuid4()):
        response = ENDPOINTS[endpoint](
            web_client(owner),
            {"live": target, "trashed": target, "document": target},
            f"?workspace={workspace.pk}",
        )
        assert (response.status_code, response.json()["code"]) == (404, "attachment_not_found")
    assert _state() == before


def test_uploads_and_saves_use_the_cost_throttle_and_lists_do_not(
    owner, workspace, web_client, monkeypatch
):
    from rest_framework.throttling import ScopedRateThrottle

    rates = {**ScopedRateThrottle.THROTTLE_RATES, "cost": "0/min"}
    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", rates)
    client, query = web_client(owner), f"?workspace={workspace.pk}"
    document = {"document": add_text(owner, workspace).pk}
    assert _post(client, query).status_code == 429
    assert ENDPOINTS["to-knowledge"](client, document, query).status_code == 429
    assert client.get(f"{BASE}{query}").status_code == 200

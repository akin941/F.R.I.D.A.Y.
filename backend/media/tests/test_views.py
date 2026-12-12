"""Phase 19 D7: role x endpoint for every `/api/v1/media` endpoint over the
Phase 4 principals, every PAT kind, a node secret and a node voice token
(only the owner's web session); a firm workspace is refused; another
workspace's image is a 404; no delete (405); the served image carries the
signature's type, `nosniff` and the sandbox CSP; lists never load the bytes;
trash/restore/keep are reversible; only `purge_trash` `image_ids` and the
retention sweep hard-delete; expiry moves to the trash."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from ai_core.images import make_png
from approvals.models import ApprovalRequest
from approvals.services import InvalidTransition, approve_request, create_request
from audit.models import AuditLog
from core.channels import CHANNEL_CLI, CHANNEL_WEB
from media import services
from media.models import GeneratedImage
from media.tasks import retention
from media.tests.conftest import BASE, MATRIX, PROMPT, store_image

pytestmark = pytest.mark.django_db


@pytest.fixture
def rows(owner, workspace):
    return {
        "live": store_image(workspace, owner),
        "trashed": store_image(workspace, owner, deleted=True),
    }


ENDPOINTS = {
    "list": lambda c, r: c.get(f"{BASE}/images"),
    "options": lambda c, r: c.get(f"{BASE}/options"),
    "image": lambda c, r: c.get(f"{BASE}/images/{r['live'].pk}"),
    "keep": lambda c, r: c.post(
        f"{BASE}/images/{r['live'].pk}/keep", {"kept": True}, format="json"
    ),
    "trash": lambda c, r: c.post(f"{BASE}/images/{r['live'].pk}/trash"),
    "restore": lambda c, r: c.post(f"{BASE}/images/{r['trashed'].pk}/restore"),
}


def _state():
    return sorted(
        GeneratedImage.all_objects.values_list("pk", "kept", "deleted_at"), key=lambda r: str(r)
    )


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, rows, endpoint, principal, expected):
    before = _state()
    response = ENDPOINTS[endpoint](principals(principal), rows)
    if expected == 200:
        assert response.status_code == 200, getattr(response, "content", b"")[:200]
    else:
        assert response.status_code == expected
        assert _state() == before


def test_a_firm_workspace_is_refused(owner, firm, web_client):
    client = web_client(owner)
    for path in (f"{BASE}/images?workspace={firm.pk}", f"{BASE}/options?workspace={firm.pk}"):
        response = client.get(path)
        assert response.status_code == 403 and response.data["reason"] == "personal_only"


def test_a_company_workspace_cannot_create_an_image_card(owner, firm):
    with pytest.raises(InvalidTransition):
        create_request(
            workspace=firm,
            actor=owner,
            tool_name="image_generate",
            payload={"arguments": {"prompt": "x", "size": "512x512"}},
            origin=ApprovalRequest.Origin.HUMAN,
            channel=CHANNEL_WEB,
        )


def test_another_workspace_is_not_found(owner, web_client, member, member_workspace):
    theirs = store_image(member_workspace, member)
    client = web_client(owner)
    assert client.get(f"{BASE}/images/{theirs.pk}").status_code == 404
    assert client.post(f"{BASE}/images/{theirs.pk}/trash").status_code == 404
    assert client.get(f"{BASE}/images?workspace={member_workspace.pk}").status_code == 404
    theirs.refresh_from_db()
    assert theirs.deleted_at is None
    # ...and another workspace's images never show in the owner's list.
    mine = store_image(owner.owned_workspaces.get(type="personal"), owner)
    listed = client.get(f"{BASE}/images").data["images"]
    assert {row["id"] for row in listed} == {str(mine.pk)}


def test_the_bff_accept_header_is_served(owner, rows, web_client):
    """`Accept: image/png, image/jpeg, image/webp` (the BFF's): the bytes,
    never a 406; an unknown id is a JSON 404."""
    import uuid

    client = web_client(owner)
    accept = "image/png, image/jpeg, image/webp"
    response = client.get(f"{BASE}/images/{rows['live'].pk}", HTTP_ACCEPT=accept)
    assert response.status_code == 200 and response["Content-Type"].startswith("image/")
    missing = client.get(f"{BASE}/images/{uuid.uuid4()}", HTTP_ACCEPT=accept)
    assert missing.status_code == 404
    assert missing["Content-Type"].startswith("application/json")


def test_no_delete(owner, rows, web_client):
    assert web_client(owner).delete(f"{BASE}/images/{rows['live'].pk}").status_code == 405


def test_the_served_image_is_typed_by_signature_and_sandboxed(owner, rows, web_client):
    response = web_client(owner).get(f"{BASE}/images/{rows['live'].pk}")
    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert response["Content-Disposition"].startswith("inline")
    assert response["Cache-Control"] == "private, no-store"
    assert response.content == bytes(rows["live"].image)


def test_stored_bytes_that_fail_the_check_are_never_served(owner, workspace, web_client):
    image = store_image(workspace, owner)
    GeneratedImage.all_objects.filter(pk=image.pk).update(image=b"<svg onload=alert(1)>")
    assert web_client(owner).get(f"{BASE}/images/{image.pk}").status_code == 404


def test_lists_never_load_the_bytes(owner, workspace, rows, web_client):
    client = web_client(owner)
    with CaptureQueriesContext(connection) as captured:
        response = client.get(f"{BASE}/images")
        client.get(f"{BASE}/images?trashed=1")
        client.get(f"{BASE}/options")
        client.post(f"{BASE}/images/{rows['live'].pk}/keep", {"kept": True}, format="json")
    assert response.status_code == 200
    image_selects = [
        q["sql"] for q in captured.captured_queries if 'FROM "media_generatedimage"' in q["sql"]
    ]
    assert image_selects
    for sql in image_selects:
        assert '"media_generatedimage"."image"' not in sql, sql
    body = response.data
    assert [row["id"] for row in body["images"]] == [str(rows["live"].pk)]
    assert body["images"][0]["prompt"] == PROMPT
    assert body["storage"]["used_bytes"] == rows["live"].size + rows["trashed"].size
    assert (body["retention_days"], body["trash_retention_days"]) == (90, 30)


def test_options_offer_local_only_without_a_cloud_row(owner, web_client):
    body = web_client(owner).get(f"{BASE}/options").data
    assert body["provider_classes"] == ["local"] and body["local_available"] is True
    assert body["sizes"] == ["512x512", "1024x1024", "1024x1536", "1536x1024"]
    assert body["budget"]["monthly_limit_usd"] == "3.0000"
    assert body["max_per_day"] == 20 and body["images_today"] == 0


def test_trash_restore_and_keep_are_reversible_and_audited(owner, rows, web_client):
    client = web_client(owner)
    live = rows["live"]
    kept = client.post(f"{BASE}/images/{live.pk}/keep", {"kept": True}, format="json").data
    assert kept["kept"] is True and kept["expires_at"] is None
    trashed = client.post(f"{BASE}/images/{live.pk}/trash").data
    assert trashed["deleted_at"] and trashed["purge_at"]
    assert client.post(f"{BASE}/images/{live.pk}/trash").status_code == 400
    restored = client.post(f"{BASE}/images/{live.pk}/restore").data
    assert restored["deleted_at"] is None
    assert client.post(f"{BASE}/images/{live.pk}/restore").status_code == 400
    assert GeneratedImage.all_objects.count() == 2  # nothing deleted
    actions = list(
        AuditLog.objects.filter(action__startswith="media.").values_list("action", flat=True)
    )
    assert sorted(actions) == ["media.image_restored", "media.image_trashed"]


def test_trash_requires_the_web_channel(owner, rows):
    with pytest.raises(services.MediaPermissionDenied):
        services.trash_image(image=rows["live"], actor=owner, channel=CHANNEL_CLI)


def test_retention_moves_to_trash_and_never_deletes(owner, workspace, settings):
    old = store_image(workspace, owner, age_days=91)
    old_kept = store_image(workspace, owner, age_days=200, kept=True)
    young = store_image(workspace, owner, age_days=10)
    assert retention() == {
        "expired": 1,
        "purged": 0,
        "references_expired": 0,
        "references_purged": 0,
    }
    old.refresh_from_db()
    assert old.deleted_at is not None
    assert GeneratedImage.objects.filter(pk__in=[old_kept.pk, young.pk]).count() == 2
    assert AuditLog.objects.filter(action="media.image_expired").count() == 1
    # Restoring an expired image keeps it, so the next sweep leaves it alone.
    services.restore_image(image=old, actor=owner, channel=CHANNEL_WEB)
    old.refresh_from_db()
    assert old.kept and old.deleted_at is None
    assert retention() == {
        "expired": 0,
        "purged": 0,
        "references_expired": 0,
        "references_purged": 0,
    }


def test_the_trash_is_purged_after_its_retention_window(owner, workspace):
    stale = store_image(workspace, owner, deleted=True)
    GeneratedImage.all_objects.filter(pk=stale.pk).update(
        deleted_at=timezone.now() - timedelta(days=31)
    )
    fresh = store_image(workspace, owner, deleted=True)
    assert retention() == {
        "expired": 0,
        "purged": 1,
        "references_expired": 0,
        "references_purged": 0,
    }
    assert list(GeneratedImage.all_objects.values_list("pk", flat=True)) == [fresh.pk]
    purged = AuditLog.objects.get(action="media.image_purged")
    assert purged.metadata["reason"] == "retention"


def test_purge_trash_image_ids_is_the_only_early_hard_delete(owner, workspace, rows, committed):
    with pytest.raises(InvalidTransition):  # only trashed rows may be named
        create_request(
            workspace=workspace,
            actor=owner,
            tool_name="purge_trash",
            payload={"image_ids": [str(rows["live"].pk)]},
            origin=ApprovalRequest.Origin.HUMAN,
            channel=CHANNEL_WEB,
        )
    request = create_request(
        workspace=workspace,
        actor=owner,
        tool_name="purge_trash",
        payload={"image_ids": [str(rows["trashed"].pk)]},
        origin=ApprovalRequest.Origin.HUMAN,
        channel=CHANNEL_WEB,
    )
    from tools.registry import get_tool

    summary = get_tool("purge_trash").describe_request(request)
    assert summary["image_count"] == 1
    assert GeneratedImage.all_objects.filter(pk=rows["trashed"].pk).exists()  # not before
    with committed():
        approve_request(approval_request=request, actor=owner, channel=CHANNEL_WEB)
    assert not GeneratedImage.all_objects.filter(pk=rows["trashed"].pk).exists()
    assert GeneratedImage.objects.filter(pk=rows["live"].pk).exists()
    purged = AuditLog.objects.get(action="media.image_purged").metadata
    assert purged["reason"] == "approval" and purged["approval_request_id"] == str(request.pk)


def test_a_restored_image_survives_the_purge_decision(owner, workspace, rows, committed):
    request = create_request(
        workspace=workspace,
        actor=owner,
        tool_name="purge_trash",
        payload={"image_ids": [str(rows["trashed"].pk)]},
        origin=ApprovalRequest.Origin.HUMAN,
        channel=CHANNEL_WEB,
    )
    services.restore_image(image=rows["trashed"], actor=owner, channel=CHANNEL_WEB)
    with committed():
        approve_request(approval_request=request, actor=owner, channel=CHANNEL_WEB)
    assert GeneratedImage.objects.filter(pk=rows["trashed"].pk).exists()


def test_storage_counts_trashed_images_until_purged(owner, workspace):
    data = make_png(600, 600)
    store_image(workspace, owner, png=data, deleted=True)
    assert services.storage_used(workspace) == len(data)

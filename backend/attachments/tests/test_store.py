"""Phase 22 branch 1: reading, the picture route, the functions branch 2
builds on, trash, both retention rules, the gated purge, `GET /status` and
the marker test (brief D14)."""

import json
import logging
from datetime import timedelta
from unittest import mock

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from ai_core.models import ModelProvider, ModelUsage
from approvals.models import ApprovalRequest
from approvals.services import InvalidTransition, approve_request, create_request
from attachments import services, tasks
from attachments.models import Attachment
from attachments.tests.conftest import (
    BASE,
    MARKER,
    add,
    add_text,
    clean_png,
    jpeg_with_exif,
    png_with_text,
    trash,
    upload,
)
from audit.models import AuditLog
from core.channels import CHANNEL_TELEGRAM, CHANNEL_WEB
from core.owner_web import OwnerWebRequired
from core.unattended import UnattendedDenied, unattended_run
from tools.registry import get_tool

pytestmark = pytest.mark.django_db


def age(row, **fields):
    Attachment.all_objects.filter(pk=row.pk).update(**fields)
    row.refresh_from_db()
    return row


def actions():
    rows = AuditLog.objects.filter(action__startswith="attachments.").order_by("created_at")
    return [row.action.removeprefix("attachments.") for row in rows]


# --- lists --------------------------------------------------------------------------


def test_lists_are_paged_and_never_load_the_content(owner, workspace, web_client):
    for index in range(51):
        add_text(owner, workspace, f"metin {index}")
    newest = add(owner, workspace)
    gone = trash(owner, add(owner, workspace))
    client = web_client(owner)
    url = f"{BASE}?workspace={workspace.pk}"
    with CaptureQueriesContext(connection) as queries:
        first = client.get(url).data
        trashed = client.get(f"{BASE}/trash?workspace={workspace.pk}").data
    selects = [q["sql"] for q in queries if "attachments_attachment" in q["sql"]]
    assert (len(first["attachments"]), first["page"], first["has_next"]) == (50, 1, True)
    assert first["attachments"][0]["id"] == str(newest.pk)
    assert len(client.get(f"{url}&page=2").data["attachments"]) == 2
    assert [row["id"] for row in trashed["attachments"]] == [str(gone.pk)]
    assert trashed["attachments"][0]["purge_at"] and not trashed["has_next"]
    assert selects
    assert not any(f'"{column}"' in sql for sql in selects for column in ("data", "text"))
    for page in ("0", "-1", "x", "9999999", "²"):
        assert client.get(f"{url}&page={page}").status_code == 400


# --- the picture route --------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "name", "content_type", "served_name"),
    [
        (clean_png(), "a.png", "image/png", "attachment.png"),
        (jpeg_with_exif(), "a.jpg", "image/jpeg", "attachment.jpg"),
    ],
)
def test_a_picture_is_served_with_closed_headers(
    owner, workspace, web_client, data, name, content_type, served_name
):
    row = add(owner, workspace, data, name, content_type)
    url = f"{BASE}/{row.pk}/image?workspace={workspace.pk}"
    client = web_client(owner)
    # The BFF's Accept matches no JSON renderer: the bytes, never a 406.
    response = client.get(url, HTTP_ACCEPT="image/png, image/jpeg")
    assert response.status_code == 200 and response.content == bytes(row.data)
    assert response["Content-Type"] == content_type
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert response["Cache-Control"] == "private, no-store"
    assert response["Content-Disposition"] == f'inline; filename="{served_name}"'
    trash(owner, row)
    assert client.get(url).status_code == 200  # the trash list shows it
    # Bytes that no longer pass the check are never served.
    age(row, data=b"<html>hi</html>")
    missing = client.get(url, HTTP_ACCEPT="image/png, image/jpeg")
    assert (missing.status_code, missing.json()["code"]) == (404, "attachment_not_found")


def test_a_document_has_no_picture(owner, workspace, web_client):
    row = add_text(owner, workspace)
    response = web_client(owner).get(f"{BASE}/{row.pk}/image?workspace={workspace.pk}")
    assert (response.status_code, response.data["code"]) == (404, "attachment_not_found")


# --- what branch 2 builds on --------------------------------------------------------


def test_get_live_keeps_the_order_and_has_one_answer(
    owner, workspace, other, other_workspace, firm
):
    first, second = add(owner, workspace), add_text(owner, workspace)
    gone = trash(owner, add(owner, workspace))
    foreign = Attachment.objects.create(
        workspace=other_workspace, created_by=other, kind="document", text="x", size=1
    )
    found = services.get_live(actor=owner, workspace=workspace, ids=[str(second.pk), first.pk])
    assert [row.pk for row in found] == [second.pk, first.pk]
    assert found[0].get_deferred_fields() == {"data", "text"} and found[0].text == "Merhaba"
    for ids in ([gone.pk], [foreign.pk], ["x"], [first.pk, first.pk], [first.pk, workspace.pk]):
        with pytest.raises(services.AttachmentNotFound):
            services.get_live(actor=owner, workspace=workspace, ids=ids)
    with pytest.raises(services.AttachmentNotFound):
        services.get_live(actor=owner, workspace=firm, ids=[first.pk])
    with pytest.raises(services.AttachmentNotFound):
        services.get_live(actor=other, workspace=workspace, ids=[first.pk])


def test_mark_attached_sets_the_first_use_only(owner, workspace):
    row, fresh = add(owner, workspace), add(owner, workspace)
    first_use = timezone.now() - timedelta(days=3)
    services.mark_attached([row], now=first_use)
    services.mark_attached([row, fresh])
    row.refresh_from_db()
    fresh.refresh_from_db()
    assert row.attached_at == first_use and fresh.attached_at > first_use
    trash(owner, fresh)
    with pytest.raises(services.AttachmentNotFound):
        services.mark_attached([row, fresh])


def test_the_service_refuses_every_other_door(owner, other, workspace, firm, settings):
    with pytest.raises(OwnerWebRequired):
        services.require_access(actor=owner, workspace=workspace, channel=CHANNEL_TELEGRAM)
    with pytest.raises(OwnerWebRequired):
        add(other, workspace)
    owner.is_agent = True
    with pytest.raises(OwnerWebRequired):
        add(owner, workspace)
    owner.is_agent = False
    with pytest.raises(services.AttachmentPersonalOnly):
        add(owner, firm)
    row = add(owner, workspace)
    with unattended_run("run-1", allowed_purposes=frozenset(), on_denied=lambda *_: None):
        for call in (
            lambda: add(owner, workspace),
            lambda: trash(owner, row),
            lambda: services.mark_attached([row]),
            lambda: services.purge_trashed_attachment(row, reason="approval"),
        ):
            with pytest.raises(UnattendedDenied):
                call()
    settings.ATTACHMENTS_ENABLED = False
    with pytest.raises(services.AttachmentsDisabled):
        add(owner, workspace)
    assert Attachment.all_objects.count() == 1


# --- trash and retention ------------------------------------------------------------


def test_trash_and_restore(owner, workspace, web_client):
    row = add(owner, workspace)
    client = web_client(owner)
    query = f"?workspace={workspace.pk}"
    assert client.post(f"{BASE}/{row.pk}/restore{query}").status_code == 404  # live
    assert client.delete(f"{BASE}/{row.pk}{query}").status_code == 204
    assert client.delete(f"{BASE}/{row.pk}{query}").status_code == 404
    assert client.get(f"{BASE}{query}").data["attachments"] == []
    restored = client.post(f"{BASE}/{row.pk}/restore{query}")
    assert restored.status_code == 200 and restored.data["deleted_at"] is None
    assert actions() == ["added", "trashed", "restored"]


def test_an_unused_attachment_expires_after_its_hours(owner, workspace, settings):
    settings.ATTACHMENT_UNATTACHED_HOURS = 24
    row, fresh = add(owner, workspace), add(owner, workspace)
    now = timezone.now()
    age(row, updated_at=now - timedelta(hours=24, minutes=1))
    age(fresh, updated_at=now - timedelta(hours=23, minutes=59))
    assert services.expires_at(row) < now < services.expires_at(fresh)
    assert tasks.expire_attachments() == 1
    assert list(Attachment.objects.all()) == [fresh]
    audit = AuditLog.objects.get(action="attachments.expired")
    assert audit.actor is None and audit.metadata["reason"] == "unattached"
    # A restore gives a fresh window.
    services.restore_attachment(attachment=row, actor=owner, channel=CHANNEL_WEB)
    assert tasks.expire_attachments() == 0


def test_a_used_attachment_expires_after_its_days(owner, workspace, settings):
    settings.ATTACHMENT_RETENTION_DAYS = 90
    old, recent = add(owner, workspace), add_text(owner, workspace)
    now = timezone.now()
    for row, days in ((old, 91), (recent, 89)):
        used = now - timedelta(days=days)
        age(row, created_at=used, attached_at=used, updated_at=used)
    assert services.expires_at(old) < now < services.expires_at(recent)
    assert tasks.expire_attachments() == 1
    assert list(Attachment.objects.all()) == [recent]
    audit = AuditLog.objects.get(action="attachments.expired")
    assert (audit.metadata["reason"], audit.metadata["retention_days"]) == ("retention", 90)
    old.refresh_from_db()
    services.restore_attachment(attachment=old, actor=owner, channel=CHANNEL_WEB)
    old.refresh_from_db()
    assert tasks.expire_attachments() == 0 and services.expires_at(old) > now


def test_the_trash_is_purged_after_its_window_even_when_disabled(owner, workspace, settings):
    row, recent, unused = (add(owner, workspace) for _ in range(3))
    now = timezone.now()
    trash(owner, recent)
    age(row, deleted_at=now - timedelta(days=settings.TRASH_RETENTION_DAYS, minutes=1))
    age(unused, updated_at=now - timedelta(days=30))
    settings.ATTACHMENTS_ENABLED = False
    assert tasks.purge_expired_trashed_attachments() == 1
    assert tasks.expire_attachments() == 1
    assert set(Attachment.all_objects.all()) == {recent, unused}
    assert AuditLog.objects.get(action="attachments.purged").metadata["reason"] == "retention"


def _purge_card(owner, workspace, row):
    return create_request(
        workspace=workspace,
        actor=owner,
        tool_name="purge_trash",
        payload={"attachment_ids": [str(row.pk)]},
        origin=ApprovalRequest.Origin.HUMAN,
        channel=CHANNEL_WEB,
    )


def test_the_gated_purge(owner, workspace, django_capture_on_commit_callbacks):
    live = add(owner, workspace)
    with pytest.raises(InvalidTransition):
        _purge_card(owner, workspace, live)
    row = trash(owner, add(owner, workspace, name=f"{MARKER}.png"))
    kept = trash(owner, add(owner, workspace))
    card, other_card = _purge_card(owner, workspace, row), _purge_card(owner, workspace, kept)
    summary = get_tool("purge_trash").describe_request(card)
    assert summary["attachment_count"] == 1 and summary["titles"] == [row.sha256]
    assert Attachment.all_objects.filter(pk=row.pk).exists()  # not before the decision
    services.restore_attachment(attachment=kept, actor=owner, channel=CHANNEL_WEB)
    with django_capture_on_commit_callbacks(execute=True):
        for request in (card, other_card):
            approve_request(approval_request=request, actor=owner, channel=CHANNEL_WEB)
    # Restored before the decision: left alone.
    assert set(Attachment.all_objects.all()) == {live, kept}
    purged = AuditLog.objects.get(action="attachments.purged").metadata
    assert (purged["reason"], purged["approval_request_id"]) == ("approval", str(card.pk))


# --- status -------------------------------------------------------------------------


def _row(name, locality, **fields):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=ModelProvider.Capability.CHAT,
        model_id="m",
        api_key_env_var="ATTACHMENT_TEST_KEY",
        base_url="http://127.0.0.1:1/v1" if locality == "local" else "https://api.example/v1",
        locality=locality,
        **fields,
    )


def test_status_shows_limits_storage_and_models(
    owner, workspace, web_client, settings, monkeypatch
):
    settings.AI_FAKE_PROVIDER = False
    monkeypatch.setenv("ATTACHMENT_TEST_KEY", "placeholder")
    ModelProvider.objects.all().delete()
    client = web_client(owner)
    url = f"{BASE}/status?workspace={workspace.pk}"

    def models():
        body = client.get(url).data
        vision = body["vision"]
        return vision["local"], vision["cloud"], body["chat_local"], body["chat_cloud"]

    add(owner, workspace)
    body = client.get(url).data
    assert body["storage"] == {"used_bytes": len(clean_png()), "max_bytes": 256 * 1024 * 1024}
    assert (body["limits"]["per_day"], body["limits"]["today"]) == (100, 1)
    assert (body["limits"]["per_message"], body["limits"]["images_per_message"]) == (4, 4)
    assert body["pdf_enabled"] is False
    assert models() == (False, False, False, False)
    # The `attachments` budget skips a cloud row whose price is unknown.
    unpriced = _row("cloud-unpriced", "cloud", supports_vision=True)
    assert models() == (False, False, False, False)
    unpriced.delete()
    price = {"input_price_per_mtok": 1, "output_price_per_mtok": 1}
    _row("cloud-text", "cloud", **price)
    assert models() == (False, False, False, True)
    _row("cloud-vision", "cloud", supports_vision=True, priority=90, **price)
    assert models() == (False, True, False, True)
    local = _row("local-a", "local", supports_vision=True, priority=1)
    _row("local-b", "local", supports_vision=True, priority=2)
    # Local but not allowed for personal data; local rows never hide the cloud one.
    assert models() == (False, True, False, True)
    local.personal_data_allowed = True
    local.save()
    assert models() == (True, True, True, True)
    # A conversation that is already personal: no cloud row is allowed there.
    url += "&personal_data=true"
    assert models() == (True, False, True, False)
    # A purpose the owner keeps local has no cloud row to offer.
    ModelProvider.objects.update(personal_data_allowed=True)
    settings.AI_LOCAL_ONLY_PURPOSES = ["chat.vision"]
    assert models() == (True, False, True, True)
    assert not ModelUsage.objects.exists()


# --- D14: the marker appears nowhere ------------------------------------------------


def test_the_label_text_and_metadata_reach_no_record(owner, workspace, web_client, caplog):
    client = web_client(owner)
    query = f"?workspace={workspace.pk}"
    with caplog.at_level(logging.DEBUG):
        for data, name, kind in (
            (png_with_text(), f"{MARKER}.png", "image/png"),
            (jpeg_with_exif(), f"{MARKER}.jpg", "image/jpeg"),
            (f"metin {MARKER}".encode(), f"{MARKER}.txt", "text/plain"),
            (MARKER.encode() + b"\xff", f"{MARKER}.txt", "text/plain"),  # refused
            (clean_png(), f"{MARKER}.exe", "image/png"),  # refused
        ):
            response = upload(client, workspace, data, name, kind)
            if response.status_code != 201:
                assert MARKER not in json.dumps(response.data)
        rows = list(Attachment.objects.all())
        assert len(rows) == 3 and all(MARKER in row.label for row in rows)
        assert not any(MARKER in repr(row) + str(row) for row in rows)
        services.mark_attached(rows)
        for row in rows:
            client.delete(f"{BASE}/{row.pk}{query}")
        client.post(f"{BASE}/{rows[0].pk}/restore{query}")
        with mock.patch.object(services, "_windows", return_value=(timedelta(-1), timedelta(-1))):
            tasks.expire_attachments()
        card = _purge_card(owner, workspace, rows[0])
        summary = get_tool("purge_trash").describe_request(card)
        with transaction.atomic():
            services.purge_trashed_attachment(
                Attachment.all_objects.get(pk=rows[1].pk), reason="retention"
            )
    assert set(actions()) == {"added", "trashed", "restored", "expired", "purged"}
    audit = json.dumps(list(AuditLog.objects.values_list("action", "metadata")), default=str)
    card_text = json.dumps([card.payload, summary], default=str)
    # SQL with its parameters, DEBUG only: the root logger runs at INFO everywhere else.
    logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name != "django.db.backends"
    )
    for text in (audit, card_text, logs):
        assert MARKER not in text
    assert not ModelUsage.objects.exists()

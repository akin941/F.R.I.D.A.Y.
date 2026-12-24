"""Phase 7b D8 (ADR-027 decision 5): Workshop pictures -- the upload
(multipart only, the streamed size guard, the sanitiser, each refusal code,
the per-day and storage caps checked before storing), serving (headers, the
re-inspection), trash/restore alone and with the build, unattached
retention and the purge. No model call anywhere here."""

import hashlib
import threading
import time
from datetime import timedelta
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.uploadhandler import TemporaryFileUploadHandler
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from ai_core import images
from ai_core.models import ModelUsage
from apps.modules.workshop import references, services, tasks
from apps.modules.workshop.models import WorkshopBuild, WorkshopCall, WorkshopReference
from apps.modules.workshop.tests.conftest import BASE, in_flight_call, new_build
from apps.modules.workshop.tests.reference_helpers import (
    JPEG_WITH_EXIF,
    PNG_WITH_TEXT,
    add,
    big_png,
    clean_png,
)
from audit.models import AuditLog
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db
URL = f"{BASE}/references"


def upload(client, data, *, provider_class=None, name="IMG_0001.HEIC", content_type="image/heic"):
    body = {"image": SimpleUploadedFile(name, data, content_type=content_type)}
    if provider_class is not None:
        body["provider_class"] = provider_class
    return client.post(URL, body, format="multipart")


# --- upload ---------------------------------------------------------------------------


def test_an_upload_is_sanitised_and_stored(owner, workspace, web_client):
    response = upload(web_client(owner), PNG_WITH_TEXT)
    assert response.status_code == 201, response.content
    body = response.data["reference"]
    row = WorkshopReference.objects.get(pk=body["id"])
    stored = bytes(row.image)
    assert b"tEXt" not in stored and b"GPS" not in stored
    assert stored == images.sanitize_input(PNG_WITH_TEXT)[0]
    assert row.sha256 == hashlib.sha256(stored).hexdigest() == body["sha256"]
    assert (row.content_type, row.width, row.height, row.size) == (
        "image/png",
        32,
        32,
        len(stored),
    )
    # The client's name and type are ignored; the default class is local.
    assert row.provider_class == "local" and row.source == "upload" and row.build_id is None
    assert body["image_url"] == f"/api/workshop/references/{row.pk}/image"
    assert not ModelUsage.objects.exists()


def test_a_jpeg_loses_its_app1(owner, workspace, web_client):
    response = upload(web_client(owner), JPEG_WITH_EXIF, provider_class="any")
    assert response.status_code == 201
    row = WorkshopReference.objects.get(pk=response.data["reference"]["id"])
    stored = bytes(row.image)
    assert b"Exif" not in stored and b"GPS" not in stored and stored[:2] == b"\xff\xd8"
    assert row.content_type == "image/jpeg" and row.provider_class == "any"


def test_the_audit_row_carries_no_bytes(owner, workspace):
    row = add(owner, workspace, provider_class="any")
    [audit] = AuditLog.objects.filter(action="workshop.reference_added")
    assert audit.metadata["sha256"] == row.sha256 and audit.metadata["provider_class"] == "any"
    assert audit.metadata["source"] == "upload" and audit.metadata["size"] == row.size
    assert set(audit.metadata) == {
        "reference_id",
        "build_id",
        "source",
        "size",
        "sha256",
        "provider_class",
    }


def test_json_is_415(owner, workspace, web_client):
    response = web_client(owner).post(URL, {"image": "x"}, format="json")
    assert response.status_code == 415
    assert not WorkshopReference.objects.exists()


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"GIF89a" + b"\x00" * 64, "unknown_type"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 40, "unknown_type"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "unknown_type"),
        (clean_png()[:-20], "truncated"),
        (clean_png() + b"PK\x03\x04zip", "malformed"),
        (clean_png(16, 16), "dimensions"),
        (b"", "empty"),
    ],
)
def test_each_refusal_reason(owner, workspace, web_client, data, reason):
    response = upload(web_client(owner), data)
    assert response.status_code == 400
    assert response.data["code"] == "workshop_reference_invalid"
    assert response.data["reason"] == reason
    assert not WorkshopReference.objects.exists()


def test_a_missing_part_or_unknown_class_is_invalid(owner, workspace, web_client):
    client = web_client(owner)
    assert client.post(URL, {}, format="multipart").data["code"] == "invalid"
    assert upload(client, clean_png(), provider_class="cloud").data["code"] == "invalid"
    assert not WorkshopReference.objects.exists()


def test_a_declared_length_over_the_cap_is_413_before_parsing(owner, workspace, web_client):
    with (
        mock.patch.object(references, "max_request_bytes", return_value=1_000),
        mock.patch.object(TemporaryFileUploadHandler, "__init__") as init,
    ):
        response = upload(web_client(owner), clean_png(400, 400))
    assert response.status_code == 413
    assert response.data["code"] == "workshop_reference_too_large"
    init.assert_not_called()
    assert not WorkshopReference.objects.exists()


def test_streamed_bytes_over_the_cap_abort_whatever_the_header_says(
    owner, workspace, web_client, settings
):
    """The chunked case: the header check passes (no trustworthy length),
    the guard counts the bytes actually received and aborts."""
    settings.AI_VISION_MAX_BYTES = 64 * 1024
    with mock.patch.object(references, "max_request_bytes", return_value=10_000_000):
        response = upload(web_client(owner), big_png(80 * 1024))
    assert response.status_code == 413
    assert response.data["code"] == "workshop_reference_too_large"
    assert not WorkshopReference.objects.exists()
    assert not AuditLog.objects.filter(action="workshop.reference_added").exists()


def test_a_large_picture_spills_to_a_temporary_file_and_is_stored(owner, workspace, web_client):
    data = big_png(int(3.5 * 1024 * 1024))
    spilled = []
    real = TemporaryFileUploadHandler.file_complete

    def spy(self, file_size):
        result = real(self, file_size)
        spilled.append(result)
        return result

    with mock.patch.object(TemporaryFileUploadHandler, "file_complete", spy):
        response = upload(web_client(owner), data)
    assert response.status_code == 201, response.content
    assert len(spilled) == 1 and spilled[0] is not None
    assert spilled[0].closed  # read once and closed (the temporary file is gone)
    row = WorkshopReference.objects.get(pk=response.data["reference"]["id"])
    assert bytes(row.image) == data and row.size == len(data)


def test_the_daily_cap_is_checked_before_storing(owner, workspace, web_client, settings):
    settings.WORKSHOP_REFERENCES_PER_DAY = 2
    client = web_client(owner)
    assert upload(client, clean_png()).status_code == 201
    second = add(owner, workspace)
    trashed = references.trash_reference(reference=second, actor=owner, channel=CHANNEL_WEB)
    assert trashed.deleted_at is not None  # trashed uploads still count
    response = upload(client, clean_png())
    assert (response.status_code, response.data["code"]) == (429, "workshop_reference_daily_cap")
    assert WorkshopReference.all_objects.count() == 2
    # Yesterday's uploads do not count.
    WorkshopReference.all_objects.update(created_at=timezone.now() - timedelta(days=2))
    assert upload(client, clean_png()).status_code == 201


def test_the_storage_cap_counts_the_trash_and_never_deletes(owner, workspace, settings):
    settings.WORKSHOP_REFERENCE_STORAGE_MAX_MB = 10
    first = add(owner, workspace)
    references.trash_reference(reference=first, actor=owner, channel=CHANNEL_WEB)
    with mock.patch.object(
        references, "storage_cap_bytes", return_value=first.size + len(clean_png()) - 1
    ):
        with pytest.raises(references.WorkshopReferenceStorageFull) as caught:
            add(owner, workspace)
    assert caught.value.status == 409
    assert WorkshopReference.all_objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_uploads_cannot_both_pass_the_daily_cap(owner, workspace, settings):
    """Two uploads race for the last slot. The first counts and then pauses
    while holding the workspace row lock; the second must wait for that
    commit, count again and be refused. Without the lock both would count 0
    during the pause and both would be stored."""
    settings.WORKSHOP_REFERENCES_PER_DAY = 1
    real_count = references.uploads_today
    start = threading.Barrier(2)
    results = []

    def slow_count(ws):
        count = real_count(ws)
        time.sleep(0.4)  # the window a missing lock would let the other upload through
        return count

    def one():
        try:
            start.wait(timeout=5)
            add(owner, workspace)
            results.append("stored")
        except references.WorkshopReferenceDailyCap:
            results.append("cap")
        finally:
            connection.close()

    with mock.patch.object(references, "uploads_today", side_effect=slow_count):
        threads = [threading.Thread(target=one) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
    assert sorted(results) == ["cap", "stored"]
    assert WorkshopReference.all_objects.filter(workspace=workspace).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_uploads_cannot_both_pass_the_storage_cap(owner, workspace):
    cap = len(clean_png()) + 1  # room for exactly one picture
    real_used = references.storage_used
    start = threading.Barrier(2)
    results = []

    def slow_used(ws):
        used = real_used(ws)
        time.sleep(0.4)
        return used

    def one():
        try:
            start.wait(timeout=5)
            add(owner, workspace)
            results.append("stored")
        except references.WorkshopReferenceStorageFull:
            results.append("full")
        finally:
            connection.close()

    with (
        mock.patch.object(references, "storage_used", side_effect=slow_used),
        mock.patch.object(references, "storage_cap_bytes", return_value=cap),
    ):
        threads = [threading.Thread(target=one) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
    assert sorted(results) == ["full", "stored"]
    assert WorkshopReference.all_objects.filter(workspace=workspace).count() == 1


def test_an_oversized_payload_through_the_service_is_too_large(owner, workspace, settings):
    settings.AI_VISION_MAX_BYTES = 64 * 1024
    with pytest.raises(references.WorkshopReferenceTooLarge):
        add(owner, workspace, data=big_png(70 * 1024))


def test_unattended_uploads_are_refused(owner, workspace):
    from core.unattended import UnattendedDenied, unattended_run

    with unattended_run("run-1", allowed_purposes=frozenset(), on_denied=lambda *_: None):
        with pytest.raises(UnattendedDenied):
            add(owner, workspace)
    assert not WorkshopReference.objects.exists()


# --- listing and serving ------------------------------------------------------------------


def test_listing_never_loads_the_bytes(owner, workspace, web_client):
    add(owner, workspace)
    add(owner, workspace, data=JPEG_WITH_EXIF)
    client = web_client(owner)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(URL)
    assert response.status_code == 200 and len(response.data["references"]) == 2
    selects = [
        q["sql"] for q in queries.captured_queries if "workshop_workshopreference" in q["sql"]
    ]
    assert selects and not any('"image"' in sql for sql in selects)
    assert "image" not in response.data["references"][0]
    assert response.data["limits"]["per_day"] == 30


def test_serving_headers_and_the_reinspection(owner, workspace, web_client):
    row = add(owner, workspace, data=JPEG_WITH_EXIF)
    client = web_client(owner)
    response = client.get(f"{URL}/{row.pk}/image")
    assert response.status_code == 200
    assert response["Content-Type"] == "image/jpeg"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert response["Cache-Control"] == "private, no-store"
    assert response["Content-Disposition"] == 'inline; filename="reference.jpg"'
    assert response.content == bytes(row.image)
    # A stored row that no longer passes the input check is never served.
    WorkshopReference.objects.filter(pk=row.pk).update(image=b"<html>hi</html>")
    assert client.get(f"{URL}/{row.pk}/image").status_code == 404


def test_the_bff_accept_header_is_served_and_errors_stay_json(owner, workspace, web_client):
    """The BFF asks with `Accept: image/png, image/jpeg` (no JSON renderer
    matches): the bytes, never a 406; a row that no longer passes is a JSON
    404."""
    row = add(owner, workspace)
    client = web_client(owner)
    accept = "image/png, image/jpeg"
    response = client.get(f"{URL}/{row.pk}/image", HTTP_ACCEPT=accept)
    assert response.status_code == 200 and response["Content-Type"] == "image/png"
    WorkshopReference.objects.filter(pk=row.pk).update(image=b"<html>hi</html>")
    missing = client.get(f"{URL}/{row.pk}/image", HTTP_ACCEPT=accept)
    assert missing.status_code == 404
    assert missing["Content-Type"].startswith("application/json")


def test_a_png_is_served_as_png(owner, workspace, web_client):
    row = add(owner, workspace)
    response = web_client(owner).get(f"{URL}/{row.pk}/image")
    assert response["Content-Type"] == "image/png"
    assert response["Content-Disposition"] == 'inline; filename="reference.png"'
    assert response.content == clean_png()


# --- trash, restore, retention ----------------------------------------------------------------


def test_trash_and_restore_alone(owner, workspace, web_client):
    row = add(owner, workspace)
    client = web_client(owner)
    trashed = client.post(f"{URL}/{row.pk}/trash")
    assert trashed.status_code == 200 and trashed.data["reference"]["deleted_at"]
    assert client.get(URL).data["references"] == []
    assert [r["id"] for r in client.get(f"{URL}/trash").data["references"]] == [str(row.pk)]
    assert client.post(f"{URL}/{row.pk}/trash").status_code == 404
    restored = client.post(f"{URL}/{row.pk}/restore")
    assert restored.status_code == 200 and restored.data["reference"]["deleted_at"] is None
    actions = list(
        AuditLog.objects.filter(action__startswith="workshop.reference_")
        .order_by("created_at")
        .values_list("action", flat=True)
    )
    assert actions == [
        "workshop.reference_added",
        "workshop.reference_trashed",
        "workshop.reference_restored",
    ]


def _attach(row, build):
    WorkshopReference.all_objects.filter(pk=row.pk).update(build=build)
    row.refresh_from_db()
    return row


def test_a_picture_follows_its_build_through_trash_and_restore(owner, workspace):
    build = new_build(owner, workspace)
    attached = _attach(add(owner, workspace), build)
    alone = _attach(add(owner, workspace), build)
    references.trash_reference(reference=alone, actor=owner, channel=CHANNEL_WEB)
    services.trash_build(build=build, actor=owner, channel=CHANNEL_WEB)
    attached.refresh_from_db()
    build.refresh_from_db()
    assert attached.deleted_at == WorkshopBuild.all_objects.get(pk=build.pk).deleted_at
    # Not alone while its build is in the trash.
    with pytest.raises(services.WorkshopInvalidTransition):
        references.restore_reference(reference=attached, actor=owner, channel=CHANNEL_WEB)
    services.restore_build(build=build, actor=owner, channel=CHANNEL_WEB)
    attached.refresh_from_db()
    alone.refresh_from_db()
    assert attached.deleted_at is None
    assert alone.deleted_at is not None  # trashed on its own earlier: stays


def test_a_picture_in_use_is_not_trashed(owner, workspace):
    build = new_build(owner, workspace, versions=0)
    row = _attach(add(owner, workspace), build)
    call = in_flight_call(build, owner)
    WorkshopCall.objects.filter(pk=call.pk).update(reference=row)
    with pytest.raises(services.WorkshopBusy):
        references.trash_reference(reference=row, actor=owner, channel=CHANNEL_WEB)


def test_unattached_pictures_move_to_the_trash_then_are_purged(owner, workspace, settings):
    settings.WORKSHOP_REFERENCE_UNATTACHED_HOURS = 24
    old = add(owner, workspace)
    fresh = add(owner, workspace)
    attached = _attach(add(owner, workspace), new_build(owner, workspace))
    past = timezone.now() - timedelta(hours=25)
    WorkshopReference.all_objects.filter(pk__in=[old.pk, attached.pk]).update(
        created_at=past, updated_at=past
    )
    result = tasks.retention()
    assert result["references_expired"] == 1 and result["references_purged"] == 0
    old.refresh_from_db()
    fresh.refresh_from_db()
    attached.refresh_from_db()
    assert old.deleted_at is not None and fresh.deleted_at is None and attached.deleted_at is None
    assert AuditLog.objects.filter(
        action="workshop.reference_trashed", metadata__reason="retention"
    ).exists()
    # A restore gives a fresh window.
    references.restore_reference(reference=old, actor=owner, channel=CHANNEL_WEB)
    assert references.expire_unattached() == 0
    references.trash_reference(reference=old, actor=owner, channel=CHANNEL_WEB)
    WorkshopReference.all_objects.filter(pk=old.pk).update(
        deleted_at=timezone.now() - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    )
    assert tasks.retention()["references_purged"] == 1
    assert not WorkshopReference.all_objects.filter(pk=old.pk).exists()
    assert AuditLog.objects.filter(action="workshop.reference_purged").exists()


def test_a_build_purge_takes_its_pictures(owner, workspace, settings):
    build = new_build(owner, workspace)
    row = _attach(add(owner, workspace), build)
    services.trash_build(build=build, actor=owner, channel=CHANNEL_WEB)
    WorkshopBuild.all_objects.filter(pk=build.pk).update(
        deleted_at=timezone.now() - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    )
    assert services.purge_expired_trashed_builds() == 1
    assert not WorkshopReference.all_objects.filter(pk=row.pk).exists()
    assert AuditLog.objects.filter(
        action="workshop.reference_purged", metadata__reason="build"
    ).exists()

"""Phase 22 branch 1 (brief D2, D7, D10): the upload -- each accepted type,
each refusal code, the size guards, the label, the two caps (also under two
concurrent uploads) and the local day boundary. No model call anywhere."""

import hashlib
import threading
import time
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.db import connection

from ai_core.models import ModelUsage
from attachments import services
from attachments.models import Attachment
from attachments.tests.conftest import (
    BASE,
    MARKER,
    MATRIX,
    add,
    add_text,
    big_png,
    clean_png,
    jpeg_with_exif,
    png_with_text,
    trash,
    upload,
)
from audit.models import AuditLog

pytestmark = pytest.mark.django_db


def refused(response, status, code, reason=None):
    assert (response.status_code, response.data["code"]) == (status, code), response.data
    assert response.data.get("reason") == reason
    assert not Attachment.all_objects.exists()
    assert not AuditLog.objects.filter(action__startswith="attachments.").exists()


# --- accepted types -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "name", "content_type"),
    [
        (png_with_text(), "foto.png", "image/png"),
        (jpeg_with_exif(), "foto.JPG", "image/jpeg"),
        (jpeg_with_exif(), "foto.jpeg", "image/jpeg"),
    ],
)
def test_a_picture_is_stored_without_its_metadata(
    owner, workspace, web_client, data, name, content_type
):
    response = upload(web_client(owner), workspace, data, name, content_type)
    assert response.status_code == 201, response.content
    row = Attachment.objects.get(pk=response.data["id"])
    stored = bytes(row.data)
    assert MARKER.encode() in data and MARKER.encode() not in stored
    assert (row.kind, row.content_type, row.text) == ("image", content_type, "")
    assert (row.width, row.height, row.size) == (64, 48, len(stored))
    assert row.sha256 == hashlib.sha256(stored).hexdigest()
    assert (row.label, row.created_by, row.attached_at) == (name, owner, None)
    assert "text" not in response.data and "data" not in response.data
    assert not ModelUsage.objects.exists()


def test_a_pictures_type_comes_from_its_bytes(owner, workspace):
    row = add(owner, workspace, jpeg_with_exif(), name="yanlis-ad.png")
    assert row.content_type == "image/jpeg"


@pytest.mark.parametrize(
    ("name", "declared", "stored_type"),
    [
        ("not.txt", "text/plain", "text/plain"),
        ("not.md", "text/markdown", "text/markdown"),
        ("not.MD", "text/plain", "text/markdown"),
    ],
)
def test_a_text_file_keeps_its_text_only(owner, workspace, web_client, name, declared, stored_type):
    raw = b"\xef\xbb\xbf" + "Çağrı\r\nikinci satır".encode()
    response = upload(web_client(owner), workspace, raw, name, declared)
    assert response.status_code == 201, response.content
    row = Attachment.objects.get(pk=response.data["id"])
    assert row.text == "Çağrı\r\nikinci satır"  # the BOM is dropped
    assert (row.kind, row.content_type, row.data) == ("document", stored_type, None)
    assert (row.char_count, row.truncated, row.page_count) == (len(row.text), False, None)
    # Size and hash are those of the uploaded file.
    assert (row.size, row.sha256) == (len(raw), hashlib.sha256(raw).hexdigest())


def test_long_text_is_cut_and_says_so(owner, workspace, settings):
    settings.ATTACHMENT_TEXT_MAX_CHARS = 10_000
    exact = add_text(owner, workspace, "ş" * 10_000)
    assert (exact.char_count, exact.truncated) == (10_000, False)
    cut = add_text(owner, workspace, "ş" * 10_001)
    assert (cut.char_count, cut.truncated, len(cut.text)) == (10_000, True, 10_000)


def test_identical_uploads_are_two_rows(owner, workspace):
    assert add(owner, workspace).pk != add(owner, workspace).pk


# --- refusals -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "declared"),
    [
        ("a.gif", "image/gif"),
        ("a.svg", "image/svg+xml"),
        ("a.webp", "image/webp"),
        ("a.heic", "image/heic"),
        ("a.html", "text/html"),
        ("a.pdf", "text/plain"),
        ("a.pdf", "application/octet-stream"),
        ("a.docx", "application/octet-stream"),
        ("noextension", "image/png"),
        ("a.png.exe", "image/png"),
        ("a.png", "image/jpeg"),
        ("a.png", "application/octet-stream"),
        ("a.jpg", "text/plain"),
        ("a.txt", "text/html"),
        ("a.txt", "image/png"),
        ("a.md", "application/pdf"),
    ],
)
def test_a_wrong_extension_or_type_is_415(owner, workspace, web_client, name, declared):
    response = upload(web_client(owner), workspace, clean_png(), name, declared)
    refused(response, 415, "attachment_unsupported_type")


@pytest.mark.parametrize(("principal", "status"), [row for row in MATRIX if row[1] != 200])
def test_access_is_refused_before_the_type_is_looked_at(workspace, principals, principal, status):
    """A refused caller with a refused file learns about the access only."""
    with mock.patch.object(services, "require_type", side_effect=AssertionError) as looked:
        response = upload(principals(principal), workspace, b"x", "a.exe", "image/png")
    assert response.status_code == status
    assert not looked.called


def test_the_stores_own_door_is_also_before_the_type(owner, workspace, firm, web_client, settings):
    with mock.patch.object(services, "require_type", side_effect=AssertionError) as looked:
        refused(upload(web_client(owner), firm, b"x", "a.exe"), 403, "attachment_personal_only")
        settings.ATTACHMENTS_ENABLED = False
        refused(upload(web_client(owner), workspace, b"x", "a.exe"), 404, "attachments_disabled")
    assert not looked.called


@pytest.mark.parametrize(
    ("data", "name", "declared", "reason"),
    [
        (b"GIF89a" + b"\x00" * 64, "a.png", "image/png", "unknown_type"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "a.png", "image/png", "unknown_type"),
        (clean_png()[:-20], "a.png", "image/png", "truncated"),
        (clean_png() + b"PK\x03\x04zip", "a.png", "image/png", "malformed"),
        (clean_png(16, 16), "a.png", "image/png", "dimensions"),
        (b"", "a.png", "image/png", "empty"),
        (b"\xff\xfe\x41\x42", "a.txt", "text/plain", "not_utf8"),
        ("ğ".encode("iso-8859-9"), "a.txt", "text/plain", "not_utf8"),
        (b"a\x00b", "a.txt", "text/plain", "nul"),
        (clean_png(), "a.txt", "text/plain", "nul"),
        (b"", "a.txt", "text/plain", "empty"),
        (b"\xef\xbb\xbf \r\n\t", "a.md", "text/markdown", "empty"),
    ],
)
def test_each_invalid_reason(owner, workspace, web_client, data, name, declared, reason):
    response = upload(web_client(owner), workspace, data, name, declared)
    refused(response, 400, "attachment_invalid", reason)


def test_only_one_multipart_file_is_accepted(owner, workspace, web_client):
    client = web_client(owner)
    url = f"{BASE}?workspace={workspace.pk}"
    refused(client.post(url, {"file": "x"}, format="json"), 415, "unsupported_media_type")
    refused(client.post(url, {}, format="multipart"), 400, "invalid")
    refused(upload(client, workspace, clean_png(), field="image"), 400, "invalid")
    from django.core.files.uploadedfile import SimpleUploadedFile as File

    two = [File("a.png", clean_png(), "image/png"), File("b.png", clean_png(), "image/png")]
    refused(client.post(url, {"file": two}, format="multipart"), 400, "invalid")


def test_a_text_file_over_its_own_limit_is_413(owner, workspace, web_client, settings):
    settings.ATTACHMENT_TEXT_MAX_BYTES = 1_000
    response = upload(web_client(owner), workspace, b"a" * 1_001, "a.txt", "text/plain")
    refused(response, 413, "attachment_too_large")
    assert add_text(owner, workspace, "a" * 1_000).size == 1_000


def test_a_picture_over_its_own_limit_is_413(owner, workspace, web_client, settings):
    settings.AI_VISION_MAX_BYTES = 64 * 1024
    response = upload(web_client(owner), workspace, big_png(70 * 1024))
    refused(response, 413, "attachment_too_large")


def test_a_declared_length_over_the_cap_is_413_before_parsing(owner, workspace, web_client):
    with (
        mock.patch.object(services, "max_request_bytes", return_value=1_000),
        mock.patch("attachments.views.MaxSizeUploadHandler") as guard,
    ):
        response = upload(web_client(owner), workspace, b"a" * 5_000, "a.txt", "text/plain")
    guard.assert_not_called()
    refused(response, 413, "attachment_too_large")


def test_received_bytes_over_the_cap_abort_whatever_the_header_says(
    owner, workspace, web_client, settings
):
    """The guard counts by itself. (A chunked body never gets this far: see
    test_chunked_upload.py.)"""
    settings.AI_VISION_MAX_BYTES = settings.ATTACHMENT_TEXT_MAX_BYTES = 64 * 1024
    settings.ATTACHMENT_PDF_MAX_BYTES = 64 * 1024
    with (
        mock.patch.object(services, "max_request_bytes", return_value=10_000_000),
        # An exception, not a Mock row: the JSON encoder never ends on one.
        mock.patch.object(services, "add_upload", side_effect=AssertionError) as add_upload,
    ):
        response = upload(web_client(owner), workspace, big_png(200 * 1024))
    add_upload.assert_not_called()
    refused(response, 413, "attachment_too_large")


def test_a_large_picture_goes_through_a_temporary_file(owner, workspace, web_client):
    data = big_png(int(3.5 * 1024 * 1024))
    response = upload(web_client(owner), workspace, data)
    assert response.status_code == 201, response.content
    assert bytes(Attachment.objects.get().data) == data


# --- the label ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "label"),
    [
        ("/etc/gizli/rapor.txt", "rapor.txt"),
        ("C:\\Users\\x\\rapor.txt", "rapor.txt"),
        ("../../rapor.txt", "rapor.txt"),
        ("fatura\u202etxt.exe.txt", "faturatxt.exe.txt"),
        ("a\u200bb\u2066c\ufeff.txt", "abc.txt"),
        ("satır\nsonu\x07\x1b[31m.txt", "satır sonu[31m.txt"),
        ("  çok   boşluk\u2028.txt", "çok boşluk .txt"),
        ("u\u0308nlu\u0308.txt", "ünlü.txt"),
        ("x" * 300 + ".txt", "x" * 120),
    ],
)
def test_the_label_is_cleaned(owner, workspace, filename, label):
    assert services.clean_label(filename) == label
    assert add_text(owner, workspace, name=filename).label == label


# --- caps ---------------------------------------------------------------------------


def test_the_daily_cap_counts_the_trash(owner, workspace, web_client, settings):
    settings.ATTACHMENTS_PER_DAY = 2
    add(owner, workspace)
    trash(owner, add(owner, workspace))
    response = upload(web_client(owner), workspace, clean_png())
    assert (response.status_code, response.data["code"]) == (429, "attachment_daily_cap")
    assert Attachment.all_objects.count() == 2


def test_the_day_starts_at_local_midnight(owner, workspace, settings):
    """23:59 and 00:01 in Istanbul are the same UTC day, but two local days."""
    settings.ATTACHMENTS_PER_DAY = 1
    midnight = datetime(2026, 12, 20, tzinfo=ZoneInfo(settings.TIME_ZONE))
    row = add(owner, workspace)
    Attachment.objects.filter(pk=row.pk).update(created_at=midnight - timedelta(minutes=1))
    assert services.uploads_today(workspace, now=midnight - timedelta(seconds=1)) == 1
    assert services.uploads_today(workspace, now=midnight + timedelta(minutes=1)) == 0
    Attachment.objects.filter(pk=row.pk).update(created_at=midnight)
    assert services.uploads_today(workspace, now=midnight + timedelta(hours=23)) == 1


def test_the_storage_cap_counts_the_trash_and_never_deletes(owner, workspace, web_client):
    trash(owner, add(owner, workspace))
    add_text(owner, workspace, "şş")
    used = len(clean_png()) + 4
    assert services.storage_used(workspace) == used
    with mock.patch.object(services, "storage_max_bytes", return_value=used + 4):
        add_text(owner, workspace, "şş")  # exactly full
        response = upload(web_client(owner), workspace, b"a", "a.txt", "text/plain")
    assert (response.status_code, response.data["code"]) == (409, "attachment_storage_full")
    assert Attachment.all_objects.count() == 3


def _race(owner, workspace, spied, refusal):
    """Two uploads race for the last slot: each reads the total, then sleeps
    while holding the workspace lock. Without the lock both would pass."""
    real = getattr(services, spied)
    start = threading.Barrier(2)
    results = []

    def slow(*args, **kwargs):
        value = real(*args, **kwargs)
        time.sleep(0.4)
        return value

    def one():
        try:
            start.wait(timeout=5)
            add(owner, workspace)
            results.append("stored")
        except refusal:
            results.append("refused")
        finally:
            connection.close()

    with mock.patch.object(services, spied, side_effect=slow):
        threads = [threading.Thread(target=one) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
    assert sorted(results) == ["refused", "stored"]
    assert Attachment.all_objects.filter(workspace=workspace).count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_concurrent_uploads_respect_the_daily_cap(owner, workspace, settings):
    settings.ATTACHMENTS_PER_DAY = 1
    _race(owner, workspace, "uploads_today", services.AttachmentDailyCap)


@pytest.mark.django_db(transaction=True)
def test_two_concurrent_uploads_respect_the_storage_cap(owner, workspace):
    with mock.patch.object(services, "storage_max_bytes", return_value=len(clean_png()) + 1):
        _race(owner, workspace, "storage_used", services.AttachmentStorageFull)

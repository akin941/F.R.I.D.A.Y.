"""Phase 22 branch 4a (brief D8, D11): a PDF through the upload route, and the
lock that lets one PDF be read at a time."""

import hashlib
import json
from unittest import mock

import pytest
from django.db import OperationalError, connection, connections

from attachments import pdf, services
from attachments.models import Attachment
from attachments.tests.conftest import BASE, MARKER, add, add_text, upload
from attachments.tests.pdf_files import encrypted_pdf, make_pdf
from attachments.views import attachment_payload
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

TYPE = "application/pdf"


def send(client, workspace, data, name="rapor.pdf", declared=TYPE):
    return upload(client, workspace, data, name, declared)


def refused(response, status, code, reason=None):
    assert (response.status_code, response.data["code"]) == (status, code), response.data
    assert response.data.get("reason") == reason
    assert not Attachment.all_objects.exists()
    assert not AuditLog.objects.filter(action__startswith="attachments.").exists()


# --- the upload ----------------------------------------------------------------------


def test_a_pdf_is_stored_as_its_text(owner, workspace, web_client):
    data = make_pdf("Çağrı İstanbul'da", "ikinci ğ")
    response = send(web_client(owner), workspace, data, name=f"{MARKER}.PDF")
    assert response.status_code == 201, response.content
    assert (response.data["page_count"], response.data["truncated"]) == (2, False)
    assert "text" not in response.data
    row = Attachment.objects.get(pk=response.data["id"])
    assert row.text == "Çağrı İstanbul'da\n\nikinci ğ"
    assert (row.kind, row.content_type, row.data) == ("document", TYPE, None)
    assert (row.char_count, row.page_count) == (len(row.text), 2)
    # Size and hash are those of the file, which is not kept.
    assert (row.size, row.sha256) == (len(data), hashlib.sha256(data).hexdigest())
    audit = AuditLog.objects.get(action="attachments.added")
    assert audit.metadata["page_count"] == 2
    assert MARKER not in str(audit.metadata)


def test_an_answer_holds_plain_json_values_only(owner, workspace):
    """DRF's encoder asks an unknown object for `tolist()` and encodes the
    answer again, without an end for an object that always has one. The
    stdlib encoder here refuses anything but plain values."""
    rows = [
        add(owner, workspace),
        add_text(owner, workspace),
        add(owner, workspace, pdf.SAMPLE_PDF, name="a.pdf", declared_type=TYPE),
    ]
    for row in rows:
        for found in (row, Attachment.all_objects.get(pk=row.pk)):
            json.dumps(attachment_payload(found), allow_nan=False)
    json.dumps(services.status_summary(workspace), allow_nan=False)


def test_a_long_pdf_is_cut_and_says_so(owner, workspace, settings):
    settings.ATTACHMENT_TEXT_MAX_CHARS = 100
    row = add(owner, workspace, make_pdf("a" * 100), name="a.pdf", declared_type=TYPE)
    assert (row.char_count, row.truncated) == (100, False)
    row = add(owner, workspace, make_pdf("a" * 60, "b" * 60), name="a.pdf", declared_type=TYPE)
    assert (row.char_count, row.truncated, row.page_count) == (100, True, 2)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (encrypted_pdf("aes"), "encrypted"),
        (b"not a pdf", "unreadable"),
        (make_pdf("a", "b", "c"), "too_many_pages"),
        (make_pdf(""), "no_text"),
    ],
    ids=["encrypted", "unreadable", "too_many_pages", "no_text"],
)
def test_each_reason_reaches_the_client(owner, workspace, web_client, settings, data, reason):
    settings.ATTACHMENT_PDF_MAX_PAGES = 2
    refused(send(web_client(owner), workspace, data), 400, "attachment_invalid", reason)


def test_a_child_out_of_time_or_memory_is_too_complex(owner, workspace, web_client):
    with mock.patch.object(pdf, "_run_child", return_value=(pdf.pdf_child.EXIT_MEMORY, b"")):
        response = send(web_client(owner), workspace, pdf.SAMPLE_PDF)
    refused(response, 400, "attachment_invalid", "too_complex")


def test_a_pdf_over_its_own_limit_is_413_and_starts_no_child(
    owner, workspace, web_client, settings
):
    settings.ATTACHMENT_PDF_MAX_BYTES = len(pdf.SAMPLE_PDF) - 1
    with mock.patch.object(pdf, "_run_child") as child:
        response = send(web_client(owner), workspace, pdf.SAMPLE_PDF)
    child.assert_not_called()
    refused(response, 413, "attachment_too_large")
    settings.ATTACHMENT_PDF_MAX_BYTES = len(pdf.SAMPLE_PDF)
    assert send(web_client(owner), workspace, pdf.SAMPLE_PDF).status_code == 201


def test_the_request_limit_follows_the_pdf_limit(settings):
    settings.AI_VISION_MAX_BYTES = settings.ATTACHMENT_TEXT_MAX_BYTES = 1_000_000
    assert services.max_upload_bytes() == settings.ATTACHMENT_PDF_MAX_BYTES == 10_485_760
    settings.ATTACHMENT_PDF_ENABLED = False
    assert services.max_upload_bytes() == 1_000_000


def test_with_pdf_off_a_pdf_is_415_before_it_is_read(owner, workspace, web_client, settings):
    settings.ATTACHMENT_PDF_ENABLED = False
    client = web_client(owner)
    with (
        mock.patch.object(services, "add_upload", side_effect=AssertionError) as add_upload,
        mock.patch.object(pdf, "_run_child") as child,
    ):
        response = send(client, workspace, pdf.SAMPLE_PDF)
    add_upload.assert_not_called()  # it would get the bytes
    child.assert_not_called()
    refused(response, 415, "attachment_unsupported_type")
    with pytest.raises(services.AttachmentUnsupportedType):
        add(owner, workspace, pdf.SAMPLE_PDF, name="a.pdf", declared_type=TYPE)
    assert client.get(f"{BASE}/status?workspace={workspace.pk}").data["pdf_enabled"] is False


def test_status_names_the_pdf_limits(owner, workspace, web_client):
    body = web_client(owner).get(f"{BASE}/status?workspace={workspace.pk}").data
    assert body["pdf_enabled"] is True
    assert (body["limits"]["pdf_max_bytes"], body["limits"]["pdf_max_pages"]) == (10_485_760, 100)


# --- one at a time -------------------------------------------------------------------


@pytest.fixture
def other_session():
    """A second database session, as another worker process has."""
    other = connections.create_connection("default")
    yield other
    other.close()


def try_lock(session):
    with session.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [pdf._LOCK_KEY])
        return cursor.fetchone()[0]


def test_a_second_pdf_is_409_until_the_first_is_done(owner, workspace, web_client, other_session):
    client = web_client(owner)
    assert try_lock(other_session)
    with mock.patch.object(pdf, "_run_child") as child:
        response = send(client, workspace, pdf.SAMPLE_PDF)
    child.assert_not_called()
    refused(response, 409, "attachment_busy")
    # Another file type does not wait.
    assert upload(client, workspace, b"a", "a.txt", "text/plain").status_code == 201
    # The holder's process dies: its connection closes, Postgres lets go.
    other_session.close()
    assert send(client, workspace, pdf.SAMPLE_PDF).status_code == 201


def test_the_lock_is_held_while_reading_and_released_after(other_session):
    with mock.patch.object(pdf, "_extract", side_effect=lambda data: try_lock(other_session)):
        assert pdf.extract(b"x") is False
    assert try_lock(other_session)


@pytest.mark.parametrize("error", [RuntimeError("planted"), pdf.PdfRefused("unreadable")])
def test_the_lock_is_released_after_an_exception(other_session, error):
    with mock.patch.object(pdf, "_extract", side_effect=error), pytest.raises(type(error)):
        pdf.extract(b"x")
    assert try_lock(other_session)


@pytest.mark.django_db(transaction=True)
def test_a_connection_lost_while_reading_releases_the_lock(other_session):
    def lose(data):
        connection.close()
        return "text"

    with mock.patch.object(pdf, "_extract", side_effect=lose):
        assert pdf.extract(b"x") == "text"
    assert try_lock(other_session)


@pytest.mark.django_db(transaction=True)
def test_a_failed_release_drops_the_connection(other_session):
    real = connection.cursor

    def broken(data):
        connection.cursor = mock.Mock(side_effect=OperationalError("planted"))
        return "text"

    try:
        with mock.patch.object(pdf, "_extract", side_effect=broken):
            assert pdf.extract(b"x") == "text"
    finally:
        connection.cursor = real
    assert try_lock(other_session)

"""Phase 22 D12: `attachment_storage` and `attachment_beat` (branch 1),
`attachment_pdf` (branch 4a) -- read-only, no model call."""

import sys
from datetime import timedelta

import pytest
from django.utils import timezone

from accounts.services import register_user
from attachments import pdf
from attachments.models import Attachment
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db


def rows():
    return {r.name: (r.status, r.detail) for r in preflight.check_attachments()}


@pytest.fixture(autouse=True)
def reviewed_today(monkeypatch):
    """The real review date ages; the tests must not."""
    monkeypatch.setattr(pdf, "PYPDF_REVIEWED_ON", timezone.localdate())


def test_the_rows_on_an_empty_store():
    assert {name: status for name, (status, _) in rows().items()} == {
        "attachment_storage": PASS,
        "attachment_beat": PASS,
        # macOS refuses the memory limit.
        "attachment_pdf": WARN if sys.platform == "darwin" else PASS,
    }
    assert ("attachments", preflight.check_attachments) in preflight.CHECKS


@pytest.mark.parametrize(("megabytes", "status"), [(12, PASS), (13, WARN), (16, WARN)])
def test_storage_warns_at_80_percent(settings, megabytes, status):
    settings.ATTACHMENT_STORAGE_MAX_MB = 16
    user = register_user(email="o@test.dev", password="Str0ngDevPass!42", name="O")
    Attachment.objects.create(
        workspace=user.owned_workspaces.first(),
        created_by=user,
        kind="image",
        data=b"x" * (megabytes * 1024 * 1024),
        size=1,
    )
    assert rows()["attachment_storage"][0] == status


@pytest.mark.parametrize("missing", [name for name, _ in preflight.ATTACHMENT_BEAT_TASKS])
def test_a_missing_retention_task_fails(monkeypatch, missing):
    schedules, registered = preflight.beat_schedules()
    worker = {k: v for k, v in schedules["worker"].items() if v["task"] != missing}
    monkeypatch.setattr(
        preflight, "beat_schedules", lambda: ({**schedules, "worker": worker}, registered)
    )
    status, detail = rows()["attachment_beat"]
    assert status == FAIL and missing in detail


# --- attachment_pdf ------------------------------------------------------------------


def found(missing=(), text=pdf.SAMPLE_TEXT):
    return lambda data: pdf.PdfText(text=text, page_count=1, limits_missing=missing)


def raising(error):
    def extract(data):
        raise error

    return extract


def test_pdf_names_the_version_and_the_review_date(monkeypatch):
    monkeypatch.setattr(pdf, "extract", found())
    today = timezone.localdate().isoformat()
    assert rows()["attachment_pdf"] == (PASS, f"pypdf {pdf.PYPDF_PIN}, reviewed {today}")


def test_pdf_warns_about_the_limits_that_do_not_apply(monkeypatch):
    monkeypatch.setattr(pdf, "extract", found(missing=("RLIMIT_AS",)))
    status, detail = rows()["attachment_pdf"]
    assert status == WARN and "limits not applied: RLIMIT_AS" in detail


def test_pdf_warns_when_it_is_off_and_starts_no_child(monkeypatch, settings):
    settings.ATTACHMENT_PDF_ENABLED = False
    monkeypatch.setattr(pdf, "extract", raising(AssertionError("called")))
    status, detail = rows()["attachment_pdf"]
    assert status == WARN and "PDF is off" in detail


def test_pdf_warns_about_another_version(monkeypatch):
    monkeypatch.setattr(pdf, "extract", found())
    monkeypatch.setattr(pdf, "installed_version", lambda: "1.2.3")
    status, detail = rows()["attachment_pdf"]
    assert status == WARN and f"not the pinned {pdf.PYPDF_PIN}" in detail


@pytest.mark.parametrize(("days", "status"), [(45, PASS), (46, WARN)])
def test_pdf_warns_when_the_review_is_over_45_days_old(monkeypatch, days, status):
    monkeypatch.setattr(pdf, "extract", found())
    monkeypatch.setattr(pdf, "PYPDF_REVIEWED_ON", timezone.localdate() - timedelta(days=days))
    assert rows()["attachment_pdf"][0] == status


@pytest.mark.parametrize(
    ("extract", "status", "words"),
    [
        (raising(pdf.PdfBusy()), WARN, "run again"),
        (raising(pdf.PdfRefused("unreadable")), FAIL, "(unreadable)"),
        (raising(pdf.PdfRefused("unreadable", ["RLIMIT_AS"])), FAIL, "not applied: RLIMIT_AS"),
        (raising(OSError("no process")), FAIL, "check crashed"),
        (found(text="something else"), FAIL, "read wrongly"),
    ],
    ids=["busy", "refused", "limits", "crash", "wrong-text"],
)
def test_pdf_when_the_built_in_file_is_not_read(monkeypatch, extract, status, words):
    monkeypatch.setattr(pdf, "extract", extract)
    found_status, detail = rows()["attachment_pdf"]
    assert found_status == status and words in detail

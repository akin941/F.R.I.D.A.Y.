"""Phase 22 D12 (branch 1): `attachment_storage` and `attachment_beat` --
read-only, no model call."""

import pytest

from accounts.services import register_user
from attachments.models import Attachment
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db


def rows():
    return {r.name: (r.status, r.detail) for r in preflight.check_attachments()}


def test_both_rows_pass_on_an_empty_store():
    assert {name: status for name, (status, _) in rows().items()} == {
        "attachment_storage": PASS,
        "attachment_beat": PASS,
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

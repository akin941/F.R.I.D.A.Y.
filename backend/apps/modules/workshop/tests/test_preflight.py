"""Phase 7 D13, branch 1 rows of `workshop_pack`: state only, no model call;
PASS on a clean test stack; WARN for a call running past its timeout; FAIL
for an untiered purpose, a missing beat entry or a broken validator; a
crashing row is its own FAIL row. `manage.py preflight` prints them."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from ai_core.models import ModelUsage
from apps.modules.workshop import preflight as pack
from apps.modules.workshop.models import WorkshopCall
from apps.modules.workshop.tests.conftest import in_flight_call, new_build
from ops import preflight as ops_preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db


def _rows():
    return {row.name: row for row in ops_preflight.run_registered_checks()}


def test_a_clean_stack_passes(owner, workspace):
    rows = _rows()
    assert {name: row.status for name, row in rows.items() if name.startswith("workshop")} == {
        "workshop_pack": PASS,
        "workshop_beat": PASS,
        "workshop_validator": PASS,
        "workshop_geometry": PASS,
        "workshop_calls": PASS,
    }
    assert not ModelUsage.objects.exists()


def test_a_stuck_call_warns(owner, workspace):
    call = in_flight_call(new_build(owner, workspace), owner, status=WorkshopCall.Status.RUNNING)
    WorkshopCall.objects.filter(pk=call.pk).update(
        started_at=timezone.now() - timedelta(seconds=400)
    )
    assert _rows()["workshop_calls"].status == WARN


def test_failures(settings, monkeypatch):
    settings.AI_PURPOSE_TIERS = {
        k: v for k, v in settings.AI_PURPOSE_TIERS.items() if k != "workshop.build"
    }
    assert _rows()["workshop_pack"].status == FAIL
    monkeypatch.setattr(ops_preflight, "beat_schedules", lambda: ({"worker": {}}, set()))
    assert _rows()["workshop_beat"].status == FAIL
    monkeypatch.setattr(pack, "GOLDEN_TRIANGLES", 1)
    assert _rows()["workshop_validator"].status == FAIL


def test_a_crashing_row_is_its_own_failure(monkeypatch):
    def boom():
        raise RuntimeError("secret detail")

    monkeypatch.setattr(pack, "_calls_row", boom)
    row = _rows()["workshop_calls"]
    assert row.status == FAIL and "secret" not in row.detail


def test_manage_py_preflight_prints_the_rows(monkeypatch):
    monkeypatch.setattr(ops_preflight, "run_preflight", lambda **kwargs: [])
    out = StringIO()
    call_command("preflight", "--no-model-calls", stdout=out)
    lines = out.getvalue().strip().splitlines()
    assert any(line.startswith("PASS  workshop_pack  installed") for line in lines)
    assert lines[-1] == "5 pass / 0 fail / 0 warn"

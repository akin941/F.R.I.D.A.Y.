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
        # Phase 7b branch 3.
        "workshop_sanitizer": PASS,
        "workshop_vision_usage": PASS,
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
    assert lines[-1] == "7 pass / 0 fail / 0 warn"


# --- Phase 7b branch 3 (brief D15) -------------------------------------------------


def test_the_sanitizer_self_test_fails_when_metadata_survives(monkeypatch):
    from ai_core import images

    monkeypatch.setattr(images, "sanitize_input", lambda data: (data, None))
    row = _rows()["workshop_sanitizer"]
    assert row.status == FAIL and "png" in row.detail and "jpeg" in row.detail


def test_the_sanitizer_fixtures_really_carry_metadata():
    assert b"tEXt" in pack.selftest_png() and pack.SECRET in pack.selftest_png()
    assert b"Exif" in pack.selftest_jpeg() and pack.SECRET in pack.selftest_jpeg()


def _provider(name, capability="chat", **flags):
    from ai_core.models import ModelProvider

    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=capability,
        model_id=name,
        **flags,
    )


def test_the_vision_usage_row_fails_on_a_picture_sent_to_an_unflagged_row(owner, workspace):
    blind = _provider("blind")
    eyes = _provider("eyes", supports_vision=True)
    vision = {"vision": {"images": [], "estimated_image_tokens": 0}}
    purpose = "workshop.build_from_image"
    ModelUsage.objects.create(purpose=purpose, provider=eyes, context_report=vision)
    ModelUsage.objects.create(purpose=purpose, context_report=vision)  # a no-provider row
    assert _rows()["workshop_vision_usage"].status == PASS
    ModelUsage.objects.create(purpose=purpose, provider=blind, context_report=vision)
    assert _rows()["workshop_vision_usage"].status == FAIL


def test_the_reference_half_of_the_counting_row(owner, workspace):
    painter = _provider("painter", capability="image")
    flagged = _provider("flagged-painter", capability="image", supports_image_reference=True)
    report = {"reference_image": {}}
    ModelUsage.objects.create(purpose="image.generate", provider=flagged, context_report=report)
    assert _rows()["workshop_vision_usage"].status == PASS
    ModelUsage.objects.create(purpose="image.generate", provider=painter, context_report=report)
    assert _rows()["workshop_vision_usage"].status == FAIL


def test_the_budget_row_without_the_picture_purpose_warns(owner, workspace):
    from ai_core.models import AIBudget

    budget = AIBudget.objects.get(name="workshop")
    budget.purposes = [p for p in budget.purposes if p != "workshop.build_from_image"]
    budget.save()
    row = _rows()["workshop_pack"]
    assert row.status == WARN and "workshop.build_from_image" in row.detail


def test_a_missing_picture_prompt_fails(owner, workspace):
    from ai_core.models import PromptTemplate

    PromptTemplate.objects.filter(name="friday_workshop_build_from_image").delete()
    row = _rows()["workshop_pack"]
    assert row.status == FAIL and "friday_workshop_build_from_image" in row.detail


def test_pictures_without_any_vision_row_warn(owner, workspace, settings):
    from apps.modules.workshop.tests.reference_helpers import add

    settings.AI_FAKE_PROVIDER = False
    assert "vision: local no, any no" in _rows()["workshop_pack"].detail
    add(owner, workspace)
    row = _rows()["workshop_pack"]
    assert row.status == WARN and "no provider row can see them" in row.detail


def test_the_finish_availability_is_noted(db, settings):
    """Phase 7b branch 5 (D15): detail only, per class."""
    from apps.modules.workshop.tests.finish_helpers import image_row

    settings.AI_FAKE_PROVIDER = True
    assert "finish: local no, any no" in _rows()["workshop_pack"].detail
    image_row()
    assert "finish: local yes, any yes" in _rows()["workshop_pack"].detail

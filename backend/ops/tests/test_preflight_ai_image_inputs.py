"""Phase 7b branch 2 (ADR-027 decision 3, brief D5/D6/D15): preflight
`ai_image_inputs` -- read-only, no model call, nothing written. Every key is
a placeholder."""

import pytest

from ai_core.models import ModelProvider, ModelUsage
from ops import preflight
from ops.preflight import PASS, WARN

pytestmark = pytest.mark.django_db

KEY = "FRIDAY_TEST_IMAGE_INPUTS_KEY"


@pytest.fixture(autouse=True)
def env(monkeypatch, settings):
    settings.AI_FAKE_PROVIDER = True
    monkeypatch.setenv(KEY, "placeholder-not-a-key")


def row(name, capability, *, cloud=True, **extra):
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "capability": capability,
        "model_id": "m",
        "api_key_env_var": KEY,
        "base_url": "https://cloud.example.test/v1" if cloud else "http://127.0.0.1:8090/v1",
        "locality": "cloud" if cloud else "local",
    }
    fields.update(extra)
    return ModelProvider.objects.create(name=name, **fields)


def only(results):
    (result,) = results
    assert result.name == "ai_image_inputs"
    return result.status, result.detail


def test_none_flagged_is_a_pass():
    row("text", "chat")
    assert only(preflight.check_ai_image_inputs()) == (PASS, "vision: none; reference: none")


def test_flagged_fake_and_budget_ready_rows_pass():
    ModelProvider.objects.create(
        name="fake-local",
        provider_type="fake",
        capability="chat",
        model_id="f",
        supports_vision=True,
    )
    ModelProvider.objects.create(
        name="fake-image-local",
        provider_type="fake",
        capability="image",
        model_id="f",
        supports_image_reference=True,
    )
    row("priced-vision", "chat", supports_vision=True, input_price_per_mtok="1")
    row("ceilinged-ref", "image", supports_image_reference=True, ceiling_price_per_image="0.3")
    status, detail = only(preflight.check_ai_image_inputs())
    assert status == PASS
    assert detail == (
        "vision: fake-local, priced-vision; reference: ceilinged-ref, fake-image-local"
    )
    assert ModelUsage.objects.count() == 0


def test_a_metered_vision_row_without_a_price_warns():
    row("free-cloud-vision", "chat", supports_vision=True)
    status, detail = only(preflight.check_ai_image_inputs())
    assert status == WARN
    assert "free-cloud-vision: metered vision row with no price or ceiling" in detail


def test_a_metered_reference_row_without_a_ceiling_warns():
    row("priced-ref", "image", supports_image_reference=True, price_per_image="0.05")
    status, detail = only(preflight.check_ai_image_inputs())
    assert status == WARN
    assert "priced-ref: metered reference row with no per-image ceiling" in detail


def test_a_local_unpriced_row_needs_nothing():
    row("local-vision", "chat", cloud=False, supports_vision=True)
    row("local-ref", "image", cloud=False, supports_image_reference=True)
    assert only(preflight.check_ai_image_inputs())[0] == PASS


def test_inactive_keyless_and_fake_off_rows_are_not_listed(monkeypatch, settings):
    row("off", "chat", supports_vision=True, is_active=False)
    ModelProvider.objects.create(
        name="fake-local",
        provider_type="fake",
        capability="chat",
        model_id="f",
        supports_vision=True,
    )
    settings.AI_FAKE_PROVIDER = False
    row("keyless", "chat", supports_vision=True, api_key_env_var="FRIDAY_TEST_UNSET_KEY_XYZ")
    monkeypatch.delenv("FRIDAY_TEST_UNSET_KEY_XYZ", raising=False)
    assert only(preflight.check_ai_image_inputs()) == (PASS, "vision: none; reference: none")


def test_the_check_is_registered_after_image():
    names = [name for name, _ in preflight.CHECKS]
    assert names.index("ai_image_inputs") == names.index("image") + 1

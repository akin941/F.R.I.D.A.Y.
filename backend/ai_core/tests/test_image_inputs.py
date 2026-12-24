"""Phase 7b D5/D6 (ADR-027 decision 3): the image-input flags themselves --
the audited `set_provider_image_inputs` command (its audit row read back
here, hence this module's `audit.models` ignore_imports entry), the
read-only admin fields, `seed_ai_defaults` flagging new and existing FAKE
rows only, and the 0025 data step doing the same for existing rows."""

from importlib import import_module
from io import StringIO

import pytest
from django.apps import apps
from django.contrib import admin
from django.core.management import call_command
from django.core.management.base import CommandError

from ai_core.models import ModelProvider
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

ACTION = "ai_core.provider_image_inputs_changed"


def chat_row(name="openrouter-x", **extra):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=ModelProvider.Capability.CHAT,
        model_id="m",
        base_url="https://cloud.example.test/v1",
        api_key_env_var="FRIDAY_TEST_IMAGE_INPUTS_KEY",
        **extra,
    )


def image_row(name="image-x", **extra):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="m",
        base_url="http://127.0.0.1:8090/v1",
        api_key_env_var="FRIDAY_TEST_IMAGE_INPUTS_KEY",
        **extra,
    )


def run(*args):
    out = StringIO()
    call_command("set_provider_image_inputs", *args, stdout=out)
    return out.getvalue()


# --- the audited command ---


def test_every_real_row_starts_unflagged():
    row = chat_row()
    assert (row.supports_vision, row.supports_image_reference) == (False, False)


def test_vision_on_and_off_is_audited():
    row = chat_row()
    assert "supports_vision=True" in run(row.name, "--vision", "on")
    row.refresh_from_db()
    assert row.supports_vision is True
    entry = AuditLog.objects.get(action=ACTION)
    assert entry.metadata == {
        "via": "management_command",
        "provider": row.name,
        "provider_type": "openai_compatible",
        "capability": "chat",
        "previous": {"supports_vision": False, "supports_image_reference": False},
        "requested": {"supports_vision": True},
        "now": {"supports_vision": True, "supports_image_reference": False},
        "changed": ["supports_vision"],
        "refused": [],
    }
    assert "(unchanged)" in run(row.name, "--vision", "on")  # a no-op, still audited
    assert AuditLog.objects.filter(action=ACTION).count() == 2
    run(row.name, "--vision", "off")
    row.refresh_from_db()
    assert row.supports_vision is False
    assert AuditLog.objects.filter(action=ACTION).count() == 3


def test_reference_on_an_image_row():
    row = image_row()
    run(row.name, "--reference", "on")
    row.refresh_from_db()
    assert row.supports_image_reference is True
    assert AuditLog.objects.get(action=ACTION).metadata["changed"] == ["supports_image_reference"]


@pytest.mark.parametrize(
    "make,flag",
    [(image_row, "--vision"), (chat_row, "--reference")],
    ids=["vision-on-image-row", "reference-on-chat-row"],
)
def test_a_flag_on_the_wrong_capability_is_refused_and_audited(make, flag):
    row = make()
    with pytest.raises(CommandError, match="refused"):
        run(row.name, flag, "on")
    row.refresh_from_db()
    assert (row.supports_vision, row.supports_image_reference) == (False, False)
    entry = AuditLog.objects.get(action=ACTION)
    assert entry.metadata["refused"] and entry.metadata["changed"] == []


def test_off_is_always_allowed():
    row = image_row()
    run(row.name, "--vision", "off")
    assert AuditLog.objects.get(action=ACTION).metadata["refused"] == []


def test_unknown_row_and_missing_flags():
    with pytest.raises(CommandError, match="No ModelProvider"):
        run("nope", "--vision", "on")
    with pytest.raises(CommandError, match="--vision"):
        run(chat_row().name)
    assert not AuditLog.objects.filter(action=ACTION).exists()


def test_the_flags_are_read_only_in_the_admin():
    model_admin = admin.site._registry[ModelProvider]
    assert "supports_vision" in model_admin.readonly_fields
    assert "supports_image_reference" in model_admin.readonly_fields
    assert "supports_vision" in model_admin.list_display


# --- seed_ai_defaults: fake rows only ---


def seed():
    call_command("seed_ai_defaults", stdout=StringIO())


def test_seed_flags_new_fake_rows_and_no_other_row():
    seed()
    flags = {
        name: (vision, reference)
        for name, vision, reference in ModelProvider.objects.values_list(
            "name", "supports_vision", "supports_image_reference"
        )
    }
    assert flags.pop("fake-local") == (True, False)
    assert flags.pop("fake-image-local") == (False, True)
    assert all(value == (False, False) for value in flags.values()), flags


def test_seed_flags_existing_fake_rows():
    for name, capability in (("fake-local", "chat"), ("fake-image-local", "image")):
        ModelProvider.objects.create(
            name=name, provider_type="fake", capability=capability, model_id="fake"
        )
    seed()
    assert ModelProvider.objects.get(name="fake-local").supports_vision is True
    assert ModelProvider.objects.get(name="fake-image-local").supports_image_reference is True
    seed()  # idempotent
    assert ModelProvider.objects.get(name="fake-local").supports_vision is True


def test_seed_never_flags_a_real_row_even_under_a_seeded_name():
    lookalike = chat_row(name="fake-local")  # a real (OpenAI-compatible) row
    elsewhere = chat_row(name="my-vision-model")
    seed()
    lookalike.refresh_from_db()
    elsewhere.refresh_from_db()
    assert lookalike.supports_vision is False
    assert elsewhere.supports_vision is False


def test_reseeding_reflags_a_fake_row_and_never_sets_the_other_flag():
    seed()
    ModelProvider.objects.filter(name="fake-local").update(supports_vision=False)
    seed()
    fake_chat = ModelProvider.objects.get(name="fake-local")
    fake_image = ModelProvider.objects.get(name="fake-image-local")
    assert (fake_chat.supports_vision, fake_chat.supports_image_reference) == (True, False)
    assert (fake_image.supports_vision, fake_image.supports_image_reference) == (False, True)


# --- the 0025 data step ---


def _data_step():
    migration = import_module("ai_core.migrations.0025_provider_image_inputs")
    migration.flag_fake_rows(apps, None)


def test_the_data_step_flags_existing_fake_rows_only():
    ModelProvider.objects.create(
        name="fake-local", provider_type="fake", capability="chat", model_id="f"
    )
    ModelProvider.objects.create(
        name="fake-image-local", provider_type="fake", capability="image", model_id="f"
    )
    other_fake = ModelProvider.objects.create(
        name="fake-embedding-local", provider_type="fake", capability="embedding", model_id="f"
    )
    real = chat_row(name="real-vision-candidate")
    _data_step()
    assert ModelProvider.objects.get(name="fake-local").supports_vision is True
    assert ModelProvider.objects.get(name="fake-image-local").supports_image_reference is True
    for row in (other_fake, real):
        row.refresh_from_db()
        assert (row.supports_vision, row.supports_image_reference) == (False, False)


def test_the_data_step_skips_a_real_row_named_like_a_fake_one():
    chat_row(name="fake-local")
    image_row(name="fake-image-local")
    _data_step()
    assert ModelProvider.objects.get(name="fake-local").supports_vision is False
    assert ModelProvider.objects.get(name="fake-image-local").supports_image_reference is False


def test_the_data_step_on_an_empty_table_does_nothing():
    _data_step()
    assert ModelProvider.objects.count() == 0

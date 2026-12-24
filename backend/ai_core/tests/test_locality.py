"""Phase 19 branch 1a (ADR-023, brief D3): `ModelProvider.locality`, the one
loopback rule (`ai_core.routing.effective_locality`), its backfill, the seed,
the audited `set_provider_locality` command and the selection-time re-check.
No network, no provider key (fake values only)."""

from importlib import import_module
from types import SimpleNamespace
from unittest import mock

import pytest
from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError

from ai_core import PROVIDER_KEY_ENV_VARS
from ai_core.adapters.base import AdapterResult
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider, ModelUsage
from ai_core.routing import CLOUD, LOCAL, effective_locality, host_is_local
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_LOCALITY_KEY"
MESSAGES = [{"role": "user", "content": "hi"}]
BASE_URL_ENV_VARS = (
    "OPENAI_BASE_URL",
    "NVIDIA_BASE_URL",
    "DEEPSEEK_BASE_URL",
    "OLLAMA_BASE_URL",
    "VOICE_BASE_URL",
    "OPENROUTER_BASE_URL",
)


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder")
    for name in BASE_URL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return settings


# --- the rule ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("base_url", "local"),
    [
        ("http://127.0.0.1:11434/v1", True),
        ("http://127.8.9.10/v1", True),
        ("http://[::1]:8000/v1", True),
        ("http://localhost:8000/v1", True),
        ("http://LOCALHOST:8000/v1", True),
        ("http://host.docker.internal:8000/v1", True),
        ("http://[::ffff:127.0.0.1]:8000/v1", True),
        ("", False),  # the vendor's own cloud endpoint
        ("http://friday-mac.local:11434/v1", False),  # mDNS: any LAN host
        ("http://192.168.1.20:11434/v1", False),
        ("http://10.0.0.5/v1", False),
        ("https://openrouter.ai/api/v1", False),
        ("http://localhost.evil.test/v1", False),
        ("http://127.0.0.1.evil.test/v1", False),
        ("not a url", False),
    ],
)
def test_loopback_rule(base_url, local):
    assert host_is_local(base_url) is local
    row = SimpleNamespace(provider_type="openai_compatible", base_url=base_url, locality=LOCAL)
    assert effective_locality(row) == (LOCAL if local else CLOUD)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:11434/v1",
        "http://[::1]:8000/v1",
        "http://localhost:8000/v1",
        "http://host.docker.internal:8000/v1",
        "http://[::ffff:127.0.0.1]:8000/v1",
        "",
        "http://friday-mac.local:11434/v1",
        "http://192.168.1.20:11434/v1",
        "https://openrouter.ai/api/v1",
        "http://localhost.evil.test/v1",
        "not a url",
        "http://[bad",
    ],
)
@pytest.mark.parametrize("provider_type", ["fake", "openai_compatible", "anthropic"])
def test_the_migrations_frozen_copy_matches_the_routing_rule(provider_type, base_url):
    """0020 carries its own frozen copy of the rule (migrations never import
    app code); today it must agree with `ai_core.routing` exactly."""
    migration = import_module("ai_core.migrations.0020_attempt_rows_and_locality")
    row = SimpleNamespace(provider_type=provider_type, base_url=base_url, locality=CLOUD)
    assert migration.locality_from_data(provider_type, base_url) == effective_locality(
        row, declared=LOCAL
    )


def test_fake_rows_are_always_local_and_declared_cloud_wins_otherwise():
    fake = SimpleNamespace(provider_type="fake", base_url="", locality=CLOUD)
    assert effective_locality(fake) == LOCAL
    proxy = SimpleNamespace(
        provider_type="openai_compatible", base_url="http://127.0.0.1:4000", locality=CLOUD
    )
    assert effective_locality(proxy) == CLOUD
    assert effective_locality(proxy, declared=LOCAL) == LOCAL


# --- backfill and seed ---------------------------------------------------------

EXPECTED_SEEDED = {
    "fake-local": LOCAL,
    "fake-embedding-local": LOCAL,
    "fake-stt-local": LOCAL,
    "fake-tts-local": LOCAL,
    "anthropic-primary": CLOUD,
    "openai-primary": CLOUD,  # empty base_url: the vendor's cloud
    "openai-embedding-primary": CLOUD,
    "nvidia-nim": CLOUD,
    "nvidia-nim-embedding": CLOUD,
    "deepseek": CLOUD,
    "ollama-local": LOCAL,  # host.docker.internal
    "ollama-embedding": LOCAL,
    "voice-stt-local": LOCAL,
    "voice-tts-local": LOCAL,
    "voice-tts-local-en": LOCAL,
    "openrouter-stt": CLOUD,
    "openrouter-tts": CLOUD,
    "openrouter": CLOUD,
    # Phase 19 D7: image rows.
    "fake-image-local": LOCAL,
    "image-local": LOCAL,  # host.docker.internal
    "openrouter-image": CLOUD,
    "apple-local": LOCAL,  # host.docker.internal
}


def _seed_everything(monkeypatch):
    for name in PROVIDER_KEY_ENV_VARS:
        monkeypatch.setenv(name, "test-not-a-real-key")
    call_command("seed_ai_defaults")


def test_seed_sets_locality_on_every_new_row(monkeypatch):
    _seed_everything(monkeypatch)
    seeded = dict(ModelProvider.objects.values_list("name", "locality"))
    assert seeded == EXPECTED_SEEDED


def test_backfill_covers_each_seeded_row(monkeypatch):
    _seed_everything(monkeypatch)
    ModelProvider.objects.update(locality=CLOUD)
    migration = import_module("ai_core.migrations.0020_attempt_rows_and_locality")
    migration.backfill_locality(apps, None)
    assert dict(ModelProvider.objects.values_list("name", "locality")) == EXPECTED_SEEDED


def test_backfill_is_from_data_not_names():
    lan = ModelProvider.objects.create(
        name="ollama-local-lookalike",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id="m",
        base_url="http://studio.local:11434/v1",
    )
    proxy = ModelProvider.objects.create(
        name="cloud-sounding-name",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id="m",
        base_url="http://127.0.0.1:4000/v1",
    )
    migration = import_module("ai_core.migrations.0020_attempt_rows_and_locality")
    migration.backfill_locality(apps, None)
    lan.refresh_from_db()
    proxy.refresh_from_db()
    assert (lan.locality, proxy.locality) == (CLOUD, LOCAL)


def test_reseeding_never_touches_an_existing_rows_locality(monkeypatch):
    _seed_everything(monkeypatch)
    ModelProvider.objects.filter(name="ollama-local").update(locality=CLOUD)
    call_command("seed_ai_defaults")
    assert ModelProvider.objects.get(name="ollama-local").locality == CLOUD


# --- set_provider_locality ------------------------------------------------------


def _row(name="ollama-x", base_url="http://host.docker.internal:11434/v1", locality=CLOUD):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id="m",
        base_url=base_url,
        api_key_env_var=KEY_ENV,
        locality=locality,
    )


def test_set_provider_locality_is_audited():
    row = _row()
    call_command("set_provider_locality", row.name, "--local")
    row.refresh_from_db()
    assert row.locality == LOCAL
    entry = AuditLog.objects.get(action="ai_core.provider_locality_changed")
    assert entry.metadata["previous"] == CLOUD
    assert entry.metadata["locality"] == LOCAL
    assert entry.metadata["changed"] is True and entry.metadata["refused"] is False

    call_command("set_provider_locality", row.name, "--local")  # no-op, still audited
    assert AuditLog.objects.filter(action="ai_core.provider_locality_changed").count() == 2
    call_command("set_provider_locality", row.name, "--cloud")
    row.refresh_from_db()
    assert row.locality == CLOUD


@pytest.mark.parametrize(
    "base_url",
    ["", "https://api.example.test/v1", "http://studio.local:11434/v1", "http://10.1.2.3/v1"],
)
def test_set_provider_locality_refuses_local_for_a_non_loopback_host(base_url):
    row = _row(base_url=base_url)
    with pytest.raises(CommandError, match="refused --local"):
        call_command("set_provider_locality", row.name, "--local")
    row.refresh_from_db()
    assert row.locality == CLOUD
    entry = AuditLog.objects.get(action="ai_core.provider_locality_changed")
    assert entry.metadata["refused"] is True and entry.metadata["changed"] is False


def test_set_provider_locality_unknown_row():
    with pytest.raises(CommandError, match="No ModelProvider"):
        call_command("set_provider_locality", "nope", "--cloud")


def test_locality_is_read_only_in_the_admin():
    from django.contrib import admin

    model_admin = admin.site._registry[ModelProvider]
    assert "locality" in model_admin.readonly_fields


# --- selection-time re-check -----------------------------------------------------


def _ok():
    return AdapterResult(text="ok", input_tokens=1, output_tokens=1)


@pytest.mark.usefixtures("no_total_budget")
def test_a_local_row_edited_to_a_cloud_host_is_cloud_at_the_next_call():
    row = _row(locality=LOCAL)
    adapter = mock.Mock()
    adapter.complete.return_value = _ok()
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        InferenceGateway().complete("chat", MESSAGES)
        assert ModelUsage.objects.get().context_report["locality"] == LOCAL
        # An admin edit of base_url; the stored locality still says local.
        ModelProvider.objects.filter(pk=row.pk).update(base_url="https://api.example.test/v1")
        ModelUsage.objects.all().delete()
        InferenceGateway().complete("chat", MESSAGES)
    assert ModelUsage.objects.get().context_report["locality"] == CLOUD
    row.refresh_from_db()
    assert row.locality == LOCAL  # stored value unchanged; the rule decides


def test_pinned_and_normal_selection_agree_on_effective_locality():
    row = _row(locality=LOCAL, base_url="http://studio.local:11434/v1")
    gateway = InferenceGateway()
    normal = gateway._select_providers(purpose="chat")
    pinned = gateway._select_providers(purpose="chat", only_provider=row.name)
    assert [p._effective_locality for p in normal] == [CLOUD]
    assert [p._effective_locality for p in pinned] == [CLOUD]
    ModelProvider.objects.filter(pk=row.pk).update(base_url="http://127.0.0.1:11434/v1")
    normal = gateway._select_providers(purpose="chat")
    pinned = gateway._select_providers(purpose="chat", only_provider=row.name)
    assert [p._effective_locality for p in normal] == [LOCAL]
    assert [p._effective_locality for p in pinned] == [LOCAL]


def test_selection_is_unchanged_by_locality():
    """Branch 1a changes no routing: a cloud row with a lower priority
    number still comes first, exactly as before."""
    cloud = _row(name="cloud-a", base_url="https://api.example.test/v1")
    cloud.priority = 1
    cloud.save(update_fields=["priority"])
    local = _row(name="local-b", locality=LOCAL)
    local.priority = 2
    local.save(update_fields=["priority"])
    selected = InferenceGateway()._select_providers(purpose="chat")
    assert [p.name for p in selected] == ["cloud-a", "local-b"]

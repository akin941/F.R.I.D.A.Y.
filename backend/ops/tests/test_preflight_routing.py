"""Phase 19 branch 2 (ADR-023 D5/D6/D10): preflight `routing_chains`.
Read-only rows; no model call, no network."""

import pytest
from django.core.cache import cache

from ai_core.models import ModelProvider
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_ROUTING_PF_KEY"


@pytest.fixture(autouse=True)
def env(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    settings.AI_MODEL_CONTEXT_WINDOWS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder")
    cache.clear()


def make(name, *, capability="chat", base_url="https://cloud.example.test/v1", locality="cloud"):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=capability,
        model_id=f"{name}-m",
        base_url=base_url,
        api_key_env_var=KEY_ENV,
        locality=locality,
    )


def rows(results):
    return {r.name: r for r in results}


def test_registered_after_ai_spend():
    names = [name for name, _ in preflight.CHECKS]
    assert names.index("routing") == names.index("ai_spend") + 1


def test_a_valid_chain_passes_and_lists_its_order(settings):
    make("a")
    make("b")
    settings.AI_ROUTING_CHAINS = {"chat": ["b", "a"]}
    result = rows(preflight.check_routing())["routing_chains:chat"]
    assert (result.status, result.detail) == (PASS, "b -> a")


def test_unknown_rows_and_wrong_capabilities_fail(settings):
    make("a")
    make("emb", capability="embedding")
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "emb", "ghost"]}
    result = rows(preflight.check_routing())["routing_chains:chat"]
    assert result.status == FAIL
    assert "emb: capability embedding, not chat" in result.detail
    assert "ghost: no such provider row" in result.detail


def test_a_row_that_may_not_serve_the_purpose_fails(settings):
    make("a")
    ModelProvider.objects.filter(pk=make("b").pk).update(allowed_purposes=["memory.extraction"])
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b"], "memory.extraction": ["b", "a"]}
    results = rows(preflight.check_routing())
    assert results["routing_chains:chat"].status == FAIL
    assert "b: may not serve this purpose" in results["routing_chains:chat"].detail
    assert results["routing_chains:memory.extraction"].status == PASS


def test_malformed_config_fails(settings):
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "a"]}
    settings.AI_ROUTING_HINTS = {"chat": "speed"}
    results = [r for r in preflight.check_routing() if r.name == "routing_chains:config"]
    assert {r.status for r in results} == {FAIL}
    assert len(results) == 2


def test_a_local_row_with_a_cloud_host_fails():
    make("drifted", base_url="http://192.168.1.20/v1", locality="local")
    make("fine", base_url="http://127.0.0.1:8000/v1", locality="local")
    by_name = rows(preflight.check_routing())
    assert by_name["routing_chains:locality:drifted"].status == FAIL
    assert "routing_chains:locality:fine" not in by_name


def test_context_window_mismatch_warns(settings):
    make("big")
    make("small")
    settings.AI_ROUTING_CHAINS = {"chat": ["big", "small"]}
    settings.AI_MODEL_CONTEXT_WINDOWS = {"big-m": 128000, "small-m": 8000}
    result = rows(preflight.check_routing())["routing_chains:chat:context"]
    assert result.status == WARN
    assert "small" in result.detail


def test_cooling_providers_and_locmem_warn(settings):
    a = make("a")
    settings.AI_ROUTING_CHAINS = {"chat": ["a"]}
    cache.set(f"ai_core:provider_cooldown:{a.pk}", 1, timeout=60)
    by_name = rows(preflight.check_routing())
    assert by_name["routing_chains:cooldown"].status == WARN
    assert "a" in by_name["routing_chains:cooldown"].detail
    # The test settings always use LocMem: cooldowns are per process.
    assert by_name["routing_chains:cache"].status == WARN


def test_cache_is_per_process_reads_the_backend(monkeypatch):
    from types import SimpleNamespace

    from ai_core import routing

    assert routing.cache_is_per_process() is True
    redis = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache"}}
    monkeypatch.setattr(routing, "settings", SimpleNamespace(CACHES=redis))
    assert routing.cache_is_per_process() is False


def test_nothing_configured_passes_even_on_locmem():
    # The test settings use LocMem; with no chain or hint the cooldown steers
    # nothing, so there is no cache WARN.
    results = preflight.check_routing()
    assert [(r.name, r.status) for r in results] == [("routing_chains", PASS)]


def test_a_hint_alone_brings_the_locmem_warn(settings):
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert rows(preflight.check_routing())["routing_chains:cache"].status == WARN


def test_a_hint_on_a_chained_purpose_warns(settings):
    make("a")
    settings.AI_ROUTING_CHAINS = {"chat": ["a"]}
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert rows(preflight.check_routing())["routing_chains:chat:hint"].status == WARN

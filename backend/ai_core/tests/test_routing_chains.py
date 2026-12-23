"""Phase 19 branch 2 (ADR-023 D5/D6): routing chains, hints, cooldowns and
the never-to-cloud rules L2/L3.

Every provider call is served by a counting `FakeAdapter` patched in at
`ai_core.gateway.get_adapter` -- no network, no provider key (a placeholder
value in a test-only env var). Locality comes from the rows' data: a
loopback `base_url` declared `local` is local, anything else cloud."""

from decimal import Decimal
from unittest import mock

import pytest
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured

from accounts.services import register_user
from ai_core import routing
from ai_core.adapters.base import AdapterError
from ai_core.adapters.fake import FAKE_RESPONSE, FakeAdapter
from ai_core.exceptions import BudgetExceeded, GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelTier, ModelUsage

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_ROUTING_KEY"
MESSAGES = [{"role": "user", "content": "x" * 40}]
CHAT = ModelProvider.Capability.CHAT
TTS = ModelProvider.Capability.TTS
LOCAL_URL = "http://127.0.0.1:11434/v1"
CLOUD_URL = "https://cloud.example.test/v1"


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_MAX_RETRIES = 0
    settings.AI_PURPOSE_TIERS = {}
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset()
    settings.AI_PROVIDER_FAILURE_THRESHOLD = 3
    settings.AI_PROVIDER_COOLDOWN_SECONDS = 60
    settings.VOICE_TTS_ROUTES = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-not-a-key")
    cache.clear()
    return settings


@pytest.fixture
def user():
    return register_user(email="route@test.dev", password="Str0ngDevPass!42", name="R")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


class CountingAdapter(FakeAdapter):
    calls = []
    failures = {}  # provider name -> retryable flag

    def _log(self, method):
        CountingAdapter.calls.append(self.provider.name)
        if self.provider.name in CountingAdapter.failures:
            raise AdapterError(
                "provider_error", retryable=CountingAdapter.failures[self.provider.name]
            )

    def complete(self, messages, params, *, purpose=""):
        self._log("complete")
        return super().complete(messages, params, purpose=purpose)

    def stream(self, messages, params, *, purpose=""):
        self._log("stream")
        return super().stream(messages, params, purpose=purpose)

    def embed(self, texts, *, purpose=""):
        self._log("embed")
        return super().embed(texts, purpose=purpose)

    def synthesize(self, text, *, params=None, purpose=""):
        self._log("synthesize")
        return super().synthesize(text, params=params, purpose=purpose)


@pytest.fixture(autouse=True)
def counting(monkeypatch):
    CountingAdapter.calls = []
    CountingAdapter.failures = {}
    monkeypatch.setattr(
        "ai_core.gateway.get_adapter", lambda provider, **kw: CountingAdapter(provider, **kw)
    )
    return CountingAdapter


def row(name, *, priority, local=False, allowed=False, capability=CHAT, **extra):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=capability,
        model_id=f"{name}-model",
        api_key_env_var=KEY_ENV,
        base_url=LOCAL_URL if local else CLOUD_URL,
        locality="local" if local else "cloud",
        priority=priority,
        personal_data_allowed=allowed,
        **extra,
    )


def gw():
    return InferenceGateway()


def complete(user, workspace, purpose="chat", **kwargs):
    return gw().complete(purpose, MESSAGES, actor=user, workspace=workspace, **kwargs)


def selection(purpose="chat", capability=CHAT, **kwargs):
    selected = gw()._select_providers(capability=capability, purpose=purpose, **kwargs)
    return [(p.name, p._routing_reason) for p in selected]


# --- startup validation ------------------------------------------------------


def test_validate_config_accepts_the_defaults_and_good_values():
    assert routing.validate_config({}, {}) == []
    assert routing.validate_config({"chat": ["a", "b", "c", "d"]}, {"x": "cost"}) == []


@pytest.mark.parametrize(
    ("chains", "hints", "fragment"),
    [
        ({"chat": ["a", "b", "c", "d", "e"]}, {}, "at most 4"),
        ({"chat": ["a", "a"]}, {}, "duplicate"),
        ({"chat": []}, {}, "non-empty list"),
        ({"chat": "a"}, {}, "non-empty list"),
        ({"chat": ["a", 3]}, {}, "provider name"),
        ([], {}, "must be an object"),
        ({}, {"chat": "speed"}, "not one of"),
    ],
)
def test_validate_config_refuses_malformed_values(chains, hints, fragment):
    errors = routing.validate_config(chains, hints)
    assert any(fragment in error for error in errors)


def test_startup_refuses_a_malformed_chain(settings):
    from django.apps import apps

    settings.AI_ROUTING_CHAINS = {"chat": ["a", "a"]}
    with pytest.raises(ImproperlyConfigured, match="duplicate"):
        apps.get_app_config("ai_core").ready()
    settings.AI_ROUTING_CHAINS = {}
    apps.get_app_config("ai_core").ready()  # valid: no error


# --- no chain / no hint: selection unchanged (pinned) ------------------------


def test_no_chain_no_hint_selection_is_unchanged():
    row("a", priority=1)
    row("b", priority=2)
    row("c", priority=3, local=True)
    assert selection() == [("a", "priority"), ("b", "fallback:1")]


def test_no_chain_tiered_selection_is_unchanged(settings):
    row("a", priority=1)
    b = row("b", priority=2)
    row("c", priority=3)
    ModelTier.objects.create(tier="mid", provider=b)
    settings.AI_PURPOSE_TIERS = {"chat": "mid"}
    assert selection() == [("b", "tier:mid"), ("a", "fallback:1")]


def test_cooldown_never_changes_an_unchained_purpose(user, workspace, counting):
    a = row("a", priority=1)
    row("b", priority=2)
    cache.set(f"ai_core:provider_cooldown:{a.pk}", 1, timeout=60)
    assert selection() == [("a", "priority"), ("b", "fallback:1")]


# --- chains ------------------------------------------------------------------


def test_chain_order_is_honoured_and_excludes_unlisted_rows(settings):
    row("a", priority=1)
    row("b", priority=2)
    row("c", priority=3)
    row("d", priority=4)
    settings.AI_ROUTING_CHAINS = {"chat": ["d", "b", "c"]}
    assert selection() == [("d", "chain:0"), ("b", "chain:1"), ("c", "chain:2")]


def test_chain_skips_ineligible_entries_keeping_their_index(settings):
    row("a", priority=1)
    row("b", priority=2, is_active=False)
    row("c", priority=3)
    settings.AI_ROUTING_CHAINS = {"chat": ["b", "missing", "c", "a"]}
    assert selection() == [("c", "chain:2"), ("a", "chain:3")]


def test_primary_fails_secondary_serves(user, workspace, settings, counting):
    row("a", priority=1, local=True)
    row("b", priority=2, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b"]}
    counting.failures = {"a": False}
    result = complete(user, workspace)
    assert result.text == FAKE_RESPONSE
    assert result.usage.provider.name == "b"
    assert result.usage.routing_reason == "chain:1"
    rows = list(ModelUsage.objects.filter(call_id=result.usage.call_id).order_by("attempt"))
    assert [(r.provider.name, r.routing_reason, r.is_final) for r in rows] == [
        ("a", "chain:0", False),
        ("b", "chain:1", True),
    ]


def test_the_whole_chain_is_walked_beyond_two(user, workspace, settings, counting):
    for index, name in enumerate(("a", "b", "c", "d")):
        row(name, priority=index + 1, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b", "c", "d"]}
    counting.failures = {"a": False, "b": False, "c": False}
    result = complete(user, workspace)
    assert result.usage.provider.name == "d"
    assert counting.calls == ["a", "b", "c", "d"]
    assert ModelUsage.objects.filter(call_id=result.usage.call_id).count() == 4


def test_every_chain_entry_fails_one_final_failure_row(user, workspace, settings, counting):
    for index, name in enumerate(("a", "b", "c")):
        row(name, priority=index + 1, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b", "c"]}
    counting.failures = {"a": False, "b": False, "c": False}
    with pytest.raises(GatewayError):
        complete(user, workspace)
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [r.provider.name for r in rows] == ["a", "b", "c"]
    assert [r.is_final for r in rows] == [False, False, True]
    assert [a["provider"] for a in rows[-1].context_report["attempts"]] == ["a", "b", "c"]


def test_streaming_walks_the_chain_until_the_first_chunk(user, workspace, settings, counting):
    for index, name in enumerate(("a", "b", "c")):
        row(name, priority=index + 1, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b", "c"]}
    counting.failures = {"a": False, "b": False}
    chunks = list(complete(user, workspace, stream=True))
    assert "".join(chunks) == FAKE_RESPONSE
    final = ModelUsage.objects.get(is_final=True)
    assert (final.provider.name, final.routing_reason) == ("c", "chain:2")
    assert ModelUsage.objects.count() == 3


def test_embedding_chain(user, workspace, settings, counting):
    row("e1", priority=1, local=True, capability=ModelProvider.Capability.EMBEDDING)
    row("e2", priority=2, local=True, capability=ModelProvider.Capability.EMBEDDING)
    settings.AI_ROUTING_CHAINS = {"memory.retrieval": ["e2", "e1"]}
    result = gw().embed("memory.retrieval", ["t"], actor=user, workspace=workspace)
    assert result.usage.provider.name == "e2"
    assert result.usage.routing_reason == "chain:0"


def test_exhausted_cloud_budget_falls_through_to_an_unmetered_chain_entry(
    user, workspace, settings, counting
):
    priced = {
        "input_price_per_mtok": Decimal("1"),
        "output_price_per_mtok": Decimal("2"),
        "max_output_tokens": 1000,
    }
    row("cloud-a", priority=1, **priced)
    row("cloud-b", priority=2, **priced)
    row("local-c", priority=3, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud-a", "cloud-b", "local-c"]}
    # One attempt's worst case is 0.00201: the window has room for none.
    AIBudget.objects.create(name="chatcap", purposes=["chat"], monthly_limit_usd=Decimal("0.002"))
    result = complete(user, workspace)
    assert result.usage.provider.name == "local-c"
    assert counting.calls == ["local-c"]
    skipped = [a for a in result.usage.context_report["attempts"] if "skipped" in a]
    assert skipped == [
        {"provider": "cloud-a", "skipped": "budget:chatcap"},
        {"provider": "cloud-b", "skipped": "budget:chatcap"},
    ]


def test_budget_refuses_every_metered_chain_entry_without_a_local_one(
    user, workspace, settings, counting
):
    priced = {
        "input_price_per_mtok": Decimal("1"),
        "output_price_per_mtok": Decimal("2"),
        "max_output_tokens": 1000,
    }
    row("cloud-a", priority=1, **priced)
    row("cloud-b", priority=2, **priced)
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud-a", "cloud-b"]}
    AIBudget.objects.create(name="chatcap", purposes=["chat"], monthly_limit_usd=Decimal("0.002"))
    with pytest.raises(BudgetExceeded):
        complete(user, workspace)
    assert counting.calls == []
    assert ModelUsage.objects.get().error_type == "budget_exceeded"


def test_metered_chain_attempts_are_each_reserved(user, workspace, settings, counting):
    priced = {
        "input_price_per_mtok": Decimal("1"),
        "output_price_per_mtok": Decimal("2"),
        "max_output_tokens": 1000,
    }
    row("cloud-a", priority=1, **priced)
    row("cloud-b", priority=2, **priced)
    row("cloud-c", priority=3, **priced)
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud-a", "cloud-b", "cloud-c"]}
    AIBudget.objects.create(name="chatcap", purposes=["chat"], monthly_limit_usd=Decimal("1"))
    counting.failures = {"cloud-a": False, "cloud-b": False}
    result = complete(user, workspace)
    rows = list(ModelUsage.objects.filter(call_id=result.usage.call_id).order_by("attempt"))
    assert [r.provider.name for r in rows] == ["cloud-a", "cloud-b", "cloud-c"]
    assert all(r.context_report["reserved_estimate_usd"] == "0.002010" for r in rows)
    assert not ModelUsage.objects.filter(error_type="in_flight").exists()


# --- cooldown (circuit breaker) ---------------------------------------------


def test_repeated_failures_cool_a_provider_down_and_it_recovers(
    user, workspace, settings, counting, monkeypatch
):
    settings.AI_MAX_RETRIES = 2  # three attempts per call
    row("a", priority=1, local=True)
    row("b", priority=2, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b"]}
    counting.failures = {"a": True}
    complete(user, workspace)
    assert counting.calls == ["a", "a", "a", "b"]

    counting.calls = []
    result = complete(user, workspace)
    assert counting.calls == ["b"]  # `a` is cooling down
    assert {"provider": "a", "skipped": "cooldown"} in result.usage.context_report["attempts"]

    # After the window `a` is tried again.
    import time as real_time

    later = real_time.time() + 61
    monkeypatch.setattr("django.core.cache.backends.locmem.time.time", lambda: later)
    counting.failures = {}
    counting.calls = []
    result = complete(user, workspace)
    assert counting.calls == ["a"]
    assert result.usage.routing_reason == "chain:0"


def test_a_success_resets_the_failure_count(settings):
    a = row("a", priority=1)
    routing.note_failure(a)
    routing.note_failure(a)
    routing.note_success(a)
    routing.note_failure(a)
    routing.note_failure(a)
    assert routing.cooling_ids([a.pk]) == set()
    routing.note_failure(a)
    assert routing.cooling_ids([a.pk]) == {a.pk}


def test_non_retryable_failures_do_not_count(user, workspace, settings, counting):
    row("a", priority=1, local=True)
    row("b", priority=2, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b"]}
    counting.failures = {"a": False}
    for _ in range(4):
        complete(user, workspace)
    assert routing.cooling_ids([ModelProvider.objects.get(name="a").pk]) == set()


def test_pinned_calls_ignore_cooldowns(user, workspace, settings, counting):
    a = row("a", priority=1, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a"]}
    cache.set(f"ai_core:provider_cooldown:{a.pk}", 1, timeout=60)
    result = complete(user, workspace, only_provider="a")
    assert result.usage.provider == a


def test_a_cache_outage_never_fails_a_call(user, workspace, settings, counting):
    row("a", priority=1, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["a"]}
    with mock.patch.object(routing.cache, "get_many", side_effect=RuntimeError("down")):
        assert complete(user, workspace).usage.provider.name == "a"


# --- hints -------------------------------------------------------------------


def test_cost_hint_orders_unmetered_first_then_cheapest(settings):
    row(
        "dear",
        priority=1,
        input_price_per_mtok=Decimal("10"),
        output_price_per_mtok=Decimal("10"),
        max_output_tokens=100,
    )
    row(
        "cheap",
        priority=2,
        input_price_per_mtok=Decimal("1"),
        output_price_per_mtok=Decimal("1"),
        max_output_tokens=100,
    )
    row("unknown", priority=3)  # metered, no price: worst case unknown
    row("local", priority=4, local=True)
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert selection() == [("local", "hint:cost"), ("cheap", "fallback:1")]


def test_cost_hint_stays_inside_the_tier_first_ordering(settings):
    dear = row(
        "dear",
        priority=1,
        input_price_per_mtok=Decimal("10"),
        output_price_per_mtok=Decimal("10"),
        max_output_tokens=100,
    )
    row("local", priority=2, local=True)
    ModelTier.objects.create(tier="mid", provider=dear)
    settings.AI_PURPOSE_TIERS = {"chat": "mid"}
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert selection() == [("dear", "hint:cost"), ("local", "fallback:1")]


def test_latency_hint_uses_p50_of_successful_rows_with_enough_samples(settings):
    slow = row("slow", priority=1)
    fast = row("fast", priority=2)
    sparse = row("sparse", priority=0)
    for _ in range(5):
        ModelUsage.objects.create(provider=slow, purpose="chat", success=True, latency_ms=900)
        ModelUsage.objects.create(provider=fast, purpose="chat", success=True, latency_ms=100)
        ModelUsage.objects.create(provider=fast, purpose="chat", success=False, latency_ms=9999)
    for _ in range(4):  # under 5 samples: priority order, after the measured
        ModelUsage.objects.create(provider=sparse, purpose="chat", success=True, latency_ms=1)
    settings.AI_ROUTING_HINTS = {"chat": "latency"}
    assert routing.latency_p50([slow.pk, fast.pk, sparse.pk]) == {slow.pk: 900, fast.pk: 100}
    assert selection() == [("fast", "hint:latency"), ("slow", "fallback:1")]


def test_quality_hint_orders_strong_mid_cheap_then_priority(settings):
    cheap = row("cheap", priority=1)
    mid = row("mid", priority=2)
    strong = row("strong", priority=3)
    row("none", priority=0)
    ModelTier.objects.create(tier="cheap", provider=cheap)
    ModelTier.objects.create(tier="mid", provider=mid)
    ModelTier.objects.create(tier="strong", provider=strong)
    ModelTier.objects.create(tier="cheap", provider=strong)
    settings.AI_ROUTING_HINTS = {"chat": "quality"}
    assert selection() == [("strong", "hint:quality"), ("mid", "fallback:1")]


def test_a_hint_never_adds_an_ineligible_provider(settings):
    row("inactive", priority=1, is_active=False, local=True)
    row("cloud", priority=2)
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert selection() == [("cloud", "only_provider")]


def test_a_chain_wins_over_a_hint(settings):
    row("a", priority=1, local=True)
    row("b", priority=2)
    settings.AI_ROUTING_CHAINS = {"chat": ["b", "a"]}
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert selection() == [("b", "chain:0"), ("a", "chain:1")]


# --- L2: a local primary never falls back to cloud (the three pinned cases) --


def test_pinned_a_non_personal_call_is_unchanged():
    row("local", priority=1, local=True, allowed=True)
    row("cloud", priority=2, allowed=True)
    assert selection(personal_data=False) == [("local", "priority"), ("cloud", "fallback:1")]


def test_pinned_b_personal_call_with_an_allowed_cloud_primary_is_unchanged():
    row("cloud", priority=1, allowed=True)
    row("local", priority=2, local=True, allowed=True)
    row("cloud-2", priority=3, allowed=True)
    assert selection(personal_data=True) == [("cloud", "priority"), ("local", "fallback:1")]


@pytest.mark.usefixtures("no_total_budget")
def test_pinned_c_personal_local_primary_drops_the_cloud_fallback(user, workspace, counting):
    row("local", priority=1, local=True, allowed=True)
    row("cloud", priority=2, allowed=True)
    assert selection(personal_data=True) == [("local", "priority")]
    counting.failures = {"local": False}
    with pytest.raises(GatewayError):
        complete(user, workspace, personal_data=True)
    assert counting.calls == ["local"]
    final = ModelUsage.objects.get(is_final=True)
    assert {"provider": "cloud", "skipped": "cloud_after_local"} in final.context_report["attempts"]


def test_l2_through_a_chain(settings):
    row("local", priority=1, local=True, allowed=True)
    row("cloud", priority=2, allowed=True)
    row("local-2", priority=3, local=True, allowed=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["local", "cloud", "local-2"]}
    assert selection(personal_data=True) == [("local", "chain:0"), ("local-2", "chain:2")]
    # A cloud chain primary is followed as configured (L1 only).
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud", "local", "local-2"]}
    assert selection(personal_data=True) == [
        ("cloud", "chain:0"),
        ("local", "chain:1"),
        ("local-2", "chain:2"),
    ]


def test_l2_through_a_tier(settings):
    local = row("local", priority=5, local=True, allowed=True)
    row("cloud", priority=1, allowed=True)
    ModelTier.objects.create(tier="cheap", provider=local)
    settings.AI_PURPOSE_TIERS = {"chat": "cheap"}
    assert selection(personal_data=True) == [("local", "tier:cheap")]
    assert selection(personal_data=False) == [("local", "tier:cheap"), ("cloud", "fallback:1")]


def test_l2_through_a_hint(settings):
    row("cloud", priority=1, allowed=True)
    row("local", priority=2, local=True, allowed=True)
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert selection(personal_data=True) == [("local", "hint:cost")]


def test_l2_through_a_route():
    row("tts-cloud", priority=1, allowed=True, capability=TTS)
    row("tts-local", priority=2, local=True, allowed=True, capability=TTS)
    assert selection(
        capability=TTS,
        purpose="voice.tts",
        personal_data=True,
        preferred="tts-local",
        preferred_reason="route:tr",
    ) == [("tts-local", "route:tr")]


def test_declared_change_tr_voice_never_falls_back_to_openrouter_tts(
    user, workspace, settings, counting
):
    """The one declared L2 behaviour change: the `tr` route's local voice row
    with an enabled, personal-allowed `openrouter-tts` behind it."""
    row("voice-tts-local", priority=5, local=True, allowed=True, capability=TTS)
    row(
        "openrouter-tts",
        priority=40,
        allowed=True,
        capability=TTS,
        price_per_mchar=Decimal("15"),
    )
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "voice-tts-local"}}
    counting.failures = {"voice-tts-local": False}
    with pytest.raises(GatewayError):
        gw().synthesize(
            "voice.tts", "merhaba", params={"language": "tr"}, actor=user, workspace=workspace
        )
    assert counting.calls == ["voice-tts-local"]
    # A route to the cloud row (a cloud primary) still falls back as before.
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "openrouter-tts"}}
    counting.failures = {"openrouter-tts": False}
    counting.calls = []
    result = gw().synthesize(
        "voice.tts", "merhaba", params={"language": "tr"}, actor=user, workspace=workspace
    )
    assert counting.calls == ["openrouter-tts", "voice-tts-local"]
    assert result.usage.provider.name == "voice-tts-local"


# --- L3: local-only calls ----------------------------------------------------


def test_local_only_refuses_a_cloud_primary(user, workspace, counting):
    row("cloud", priority=1)
    row("local", priority=2, local=True)
    result = complete(user, workspace, local_only=True)
    assert counting.calls == ["local"]
    assert result.usage.provider.name == "local"


def test_local_only_fails_closed(user, workspace, counting):
    row("cloud", priority=1)
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, local_only=True)
    assert counting.calls == []
    usage = ModelUsage.objects.get()
    assert (usage.error_type, usage.routing_reason) == ("no_provider", "local_only_required")


@pytest.mark.usefixtures("no_total_budget")
def test_local_only_purposes_setting(user, workspace, settings, counting):
    row("cloud", priority=1)
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset({"memory.extraction"})
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, purpose="memory.extraction")
    assert complete(user, workspace).usage.provider.name == "cloud"


def test_a_local_row_edited_to_a_cloud_host_is_not_local_only(user, workspace, counting):
    local = row("local", priority=1, local=True)
    ModelProvider.objects.filter(pk=local.pk).update(base_url="http://192.168.1.20/v1")
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, local_only=True)


def test_only_provider_cannot_bypass_l1_or_l3(user, workspace, counting):
    row("cloud", priority=1)
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, only_provider="cloud", local_only=True)
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, only_provider="cloud", personal_data=True)
    assert counting.calls == []


def test_embed_local_only(user, workspace, counting):
    row("e-cloud", priority=1, capability=ModelProvider.Capability.EMBEDDING)
    with pytest.raises(NoProviderAvailable):
        gw().embed("memory.retrieval", ["t"], actor=user, workspace=workspace, local_only=True)


def test_local_only_chain_keeps_only_local_entries(settings):
    row("cloud", priority=1)
    row("local", priority=2, local=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud", "local"]}
    assert selection(local_only=True) == [("local", "chain:1")]


@pytest.mark.usefixtures("no_total_budget")
def test_has_eligible_provider_applies_l3(settings):
    row("cloud", priority=1)
    assert gw().has_eligible_provider(purpose="chat") is True
    assert gw().has_eligible_provider(purpose="chat", local_only=True) is False
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset({"chat"})
    assert gw().has_eligible_provider(purpose="chat") is False


# --- review fixes: L2 decided before cooldowns and the cut --------------------


def _cool(provider):
    cache.set(f"ai_core:provider_cooldown:{provider.pk}", 1, timeout=60)


@pytest.mark.usefixtures("no_total_budget")
def test_a_cooling_local_chain_primary_never_promotes_a_cloud_row(
    user, workspace, settings, counting
):
    local = row("local-llm", priority=1, local=True, allowed=True)
    row("cloud-allowed", priority=2, allowed=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["local-llm", "cloud-allowed"]}
    _cool(local)
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, personal_data=True)
    assert counting.calls == []
    usage = ModelUsage.objects.get()
    assert (usage.error_type, usage.routing_reason) == ("no_provider", "all_cooling")
    attempts = usage.context_report["attempts"]
    assert {"provider": "cloud-allowed", "skipped": "cloud_after_local"} in attempts
    assert {"provider": "local-llm", "skipped": "cooldown"} in attempts


@pytest.mark.usefixtures("no_total_budget")
def test_a_cooling_local_hint_primary_never_promotes_a_cloud_row(
    user, workspace, settings, counting
):
    row("cloud-allowed", priority=1, allowed=True)
    local = row("local-llm", priority=2, local=True, allowed=True)
    settings.AI_ROUTING_HINTS = {"chat": "cost"}  # unmetered (local) first
    _cool(local)
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, personal_data=True)
    assert counting.calls == []
    # Non-personal, the same order: the cloud row serves while local cools.
    assert complete(user, workspace).usage.provider.name == "cloud-allowed"


def test_a_cooling_local_primary_falls_to_a_later_local_row(settings):
    local = row("local-1", priority=1, local=True, allowed=True)
    row("cloud", priority=2, allowed=True)
    row("local-2", priority=3, local=True, allowed=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["local-1", "cloud", "local-2"]}
    _cool(local)
    assert selection(personal_data=True) == [("local-2", "chain:2")]


@pytest.mark.usefixtures("no_total_budget")
def test_all_cooling_non_personal_fails_open(user, workspace, settings, counting):
    a = row("a", priority=1)
    b = row("b", priority=2)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "b"]}
    _cool(a)
    _cool(b)
    result = complete(user, workspace)
    assert counting.calls == ["a"]
    assert result.usage.routing_reason == "all_cooling"


def test_all_cooling_local_only_fails_closed(user, workspace, settings, counting):
    a = row("a", priority=1, local=True)
    row("cloud", priority=2)
    settings.AI_ROUTING_CHAINS = {"chat": ["a", "cloud"]}
    _cool(a)
    with pytest.raises(NoProviderAvailable):
        complete(user, workspace, local_only=True)
    assert counting.calls == []
    assert ModelUsage.objects.get().routing_reason == "all_cooling"


def test_l2_runs_before_the_primary_plus_one_cut():
    row("local-1", priority=1, local=True, allowed=True)
    row("cloud", priority=2, allowed=True)
    row("local-2", priority=3, local=True, allowed=True)
    assert selection(personal_data=True) == [("local-1", "priority"), ("local-2", "fallback:1")]
    # Non-personal: unchanged primary + one.
    assert selection(personal_data=False) == [("local-1", "priority"), ("cloud", "fallback:1")]


def test_entry_budget_check_sees_only_the_chain_candidates(user, workspace, settings, counting):
    row(
        "cloud-priced",
        priority=1,
        input_price_per_mtok=Decimal("1"),
        output_price_per_mtok=Decimal("2"),
        max_output_tokens=1000,
    )
    row("local", priority=2, local=True)
    AIBudget.objects.create(name="chatcap", purposes=["chat"], monthly_limit_usd=Decimal("0.01"))
    ModelUsage.objects.create(purpose="chat", estimated_cost=Decimal("1"), success=True)
    # Without a chain the priced cloud row is a candidate: the spent window
    # refuses at entry.
    with pytest.raises(BudgetExceeded):
        complete(user, workspace)
    # With an all-local chain nothing could cost anything: served.
    settings.AI_ROUTING_CHAINS = {"chat": ["local"]}
    assert complete(user, workspace).usage.provider.name == "local"
    assert counting.calls == ["local"]

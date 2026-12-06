"""Phase 19 branch 3 (ADR-023 D6/D10): preflight `provider_pools`, the
slot-0 pin of `check_providers` and the owner-gated `--pool-calls`.

Read-only rows read the database, env var NAMES and the cache; the pinned
calls go to a recording gateway (a mock) -- nothing is ever sent anywhere,
and every key is a placeholder in a test-only env var."""

import functools
import io
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command

from ai_core import pools
from ai_core.models import ModelProvider
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db

SLOT0 = "POOLTEST_API_KEY"
SLOT1 = "POOLTEST_API_KEY_2"
SLOT2 = "POOLTEST_API_KEY_3"
PLAIN = "POOLTEST_PLAIN_API_KEY"


class FakeStdin(io.StringIO):
    def __init__(self, text, *, tty):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


class RecordingGateway:
    def __init__(self):
        self.calls = []

    def complete(self, purpose, messages, *, only_provider, **kwargs):
        self.calls.append((only_provider, kwargs.get("only_key_slot")))

    def embed(self, purpose, texts, *, only_provider, **kwargs):
        self.calls.append((only_provider, kwargs.get("only_key_slot")))


@pytest.fixture(autouse=True)
def env(monkeypatch, settings):
    settings.AI_FAKE_PROVIDER = False
    monkeypatch.delenv("FRIDAY_OWNER_PROBE", raising=False)
    for name in (SLOT0, SLOT1, PLAIN):
        monkeypatch.setenv(name, "placeholder-not-a-key")
    monkeypatch.delenv(SLOT2, raising=False)
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def gateway(monkeypatch):
    recording = RecordingGateway()
    monkeypatch.setattr(preflight, "gateway_factory", lambda: recording)
    return recording


def row(name, *, slot0=SLOT0, pool=(), **extra):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id=f"{name}-model",
        api_key_env_var=slot0,
        api_key_env_vars=list(pool),
        base_url="https://cloud.example.test/v1",
        **extra,
    )


def by_name(results):
    return {r.name: r for r in results}


# --- provider_pools (read-only) --------------------------------------------------


def test_no_pool_is_one_pass_row():
    row("plain", slot0=PLAIN)
    (only,) = preflight.check_provider_pools()
    assert (only.name, only.status) == ("provider_pools", PASS)


def test_each_slot_is_reported_by_name_never_value(settings):
    provider = row("pooled", pool=[SLOT1, SLOT2])
    pools.cool_slot(provider, 1, "auth_error")
    results = by_name(preflight.check_provider_pools())
    assert results["provider_pools:pooled:0"].status == PASS
    assert results["provider_pools:pooled:1"].status == WARN
    assert "auth error" in results["provider_pools:pooled:1"].detail
    assert results["provider_pools:pooled:2"].status == WARN
    assert "not set" in results["provider_pools:pooled:2"].detail
    # Tests use LocMem: slot cooldowns are per process.
    assert results["provider_pools:cache"].status == WARN
    assert all("placeholder-not-a-key" not in r.detail for r in results.values())


def test_a_rate_limited_slot_warns():
    provider = row("pooled", pool=[SLOT1])
    pools.cool_slot(provider, 0, "rate_limit", 30)
    results = by_name(preflight.check_provider_pools())
    assert results["provider_pools:pooled:0"].status == WARN
    assert "rate limit" in results["provider_pools:pooled:0"].detail
    assert results["provider_pools:pooled:1"].status == PASS


@pytest.mark.parametrize("bad", ["DJANGO_SECRET_KEY", "lower_api_key", "FRIDAY_CREDENTIAL_KEY"])
def test_a_denied_or_malformed_pool_name_fails(bad):
    row("pooled", pool=[bad, SLOT1])
    results = by_name(preflight.check_provider_pools())
    assert results["provider_pools:pooled"].status == FAIL
    assert results["provider_pools:pooled:1"].status == FAIL
    assert "never read" in results["provider_pools:pooled:1"].detail
    assert results["provider_pools:pooled:2"].status == PASS


def test_a_slot0_name_off_the_rule_only_warns():
    row("legacy", slot0="LEGACY_TOKEN", pool=[SLOT1])
    results = by_name(preflight.check_provider_pools())
    assert results["provider_pools:legacy:0"].status == WARN
    assert results["provider_pools:legacy:1"].status == PASS


def test_pools_is_registered_and_read_only():
    assert ("pools", preflight.check_provider_pools) in preflight.CHECKS


# --- check_providers: slot 0 pin ------------------------------------------------


def test_check_providers_pins_a_pooled_row_to_slot_0_only(gateway):
    row("plain", slot0=PLAIN)
    row("pooled", pool=[SLOT1])
    results = by_name(preflight.check_providers())
    assert results["provider:plain"].status == PASS
    assert results["provider:pooled"].status == PASS
    assert sorted(gateway.calls) == [("plain", None), ("pooled", 0)]


def test_a_pooled_row_with_slot_0_unset_is_not_called(gateway, monkeypatch):
    monkeypatch.delenv(SLOT0)
    row("pooled", pool=[SLOT1])
    results = by_name(preflight.check_providers())
    assert results["provider:pooled"].status == WARN
    assert "slot 0" in results["provider:pooled"].detail
    assert gateway.calls == []
    # ... but the row is keyed (eligible) through slot 1.
    assert preflight._provider_skip_reason(ModelProvider.objects.get(name="pooled")) == ""


# --- --pool-calls (owner step) --------------------------------------------------


def test_pool_calls_without_the_owner_opt_in_call_nothing(gateway):
    row("pooled", pool=[SLOT1, SLOT2])
    results = preflight.check_pool_calls(allowed=False)
    assert [(r.name, r.status, r.detail) for r in results] == [
        ("pool_call:pooled:0", WARN, preflight.OWNER_STEP_SKIPPED),
        ("pool_call:pooled:1", WARN, preflight.OWNER_STEP_SKIPPED),
    ]
    assert gateway.calls == []


def test_pool_calls_allowed_pin_each_set_slot(gateway):
    row("pooled", pool=[SLOT1, SLOT2])
    row("plain", slot0=PLAIN)
    results = preflight.check_pool_calls(allowed=True)
    assert [(r.name, r.status) for r in results] == [
        ("pool_call:pooled:0", PASS),
        ("pool_call:pooled:1", PASS),
    ]
    assert gateway.calls == [("pooled", 0), ("pooled", 1)]


def test_pool_calls_with_no_pool():
    (only,) = preflight.check_pool_calls(allowed=True)
    assert (only.name, only.status) == ("pool_calls", WARN)


@pytest.fixture
def command(monkeypatch, gateway):
    row("pooled", pool=[SLOT1])
    monkeypatch.setattr(
        preflight,
        "run_preflight",
        functools.partial(preflight.run_preflight, checks=()),
    )
    return gateway


def _run(*args):
    out = StringIO()
    call_command("preflight", *args, stdout=out)
    return out.getvalue()


def test_command_pool_calls_are_owner_steps_by_default(command, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    out = _run("--pool-calls")
    assert "WARN  pool_call:pooled:0  owner step: cloud call skipped" in out
    assert command.calls == []


def test_command_pool_calls_need_a_tty(command, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=False))
    out = _run("--pool-calls")
    assert "owner step" in out
    assert command.calls == []


def test_command_pool_calls_need_a_typed_yes(command, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("no\n", tty=True))
    _run("--pool-calls")
    assert command.calls == []


def test_command_pool_calls_with_the_owner_opt_in(command, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    out = _run("--pool-calls")
    # The prompt names each slot by env var NAME (never a value).
    assert f"pooled slot 1 ({SLOT1})" in out
    assert "placeholder-not-a-key" not in out
    assert "PASS  pool_call:pooled:1" in out
    assert command.calls == [("pooled", 0), ("pooled", 1)]


def test_command_pool_calls_with_no_model_calls(command, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    out = _run("--pool-calls", "--no-model-calls")
    assert "WARN  pool_calls  skipped (--no-model-calls)" in out
    assert command.calls == []

"""Phase 19 branch 3 (ADR-023 D6): provider key pools.

Every provider call is served by a scripted adapter patched in at
`ai_core.gateway.get_adapter` (or, for the adapters' own 429 parsing, an
`httpx.MockTransport` / a constructed SDK error with a hand-written fixture
response) -- no network, and every key is a placeholder value in a
test-only env var. Covers: the env var name rule, the audited
`set_provider_key_pool` command, eligibility with only a later slot set,
429 rotation without the backoff sleep, `Retry-After` honoured and capped,
every slot cooling -> the next provider, auth errors cooling one slot,
other errors keeping retry/backoff, pool size 1 unchanged, interaction
with routing cooldowns and reservations, key-slot pins and that no key
value reaches a row, a log, an audit row or an exception."""

import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
from io import StringIO
from pathlib import Path
from unittest import mock

import anthropic
import httpx
import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command

from accounts.services import register_user
from ai_core import pools, routing
from ai_core.adapters import get_adapter, parse_retry_after
from ai_core.adapters.anthropic import _wrap_error as anthropic_wrap_error
from ai_core.adapters.base import AdapterError, AdapterResult, BaseAdapter
from ai_core.adapters.fake import FakeAdapter
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from audit.models import AuditLog

# The cloud rows here carry no price: these tests are about calls no budget covers.
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("no_total_budget")]

FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "rate_limit_429.json").read_text()
)
# Placeholder values only; each is distinctive so a leak would be visible.
SLOT0 = "POOLTEST_API_KEY"
SLOT1 = "POOLTEST_API_KEY_2"
SLOT2 = "POOLTEST_API_KEY_3"
VALUES = {
    SLOT0: "placeholder-value-slot0-zz91",
    SLOT1: "placeholder-value-slot1-zz92",
    SLOT2: "placeholder-value-slot2-zz93",
}
OTHER_KEY = "POOLTEST_OTHER_API_KEY"
MESSAGES = [{"role": "user", "content": "x" * 40}]
CLOUD_URL = "https://cloud.example.test/v1"


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_MAX_RETRIES = 2
    settings.AI_PURPOSE_TIERS = {}
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset()
    settings.AI_PROVIDER_FAILURE_THRESHOLD = 3
    settings.AI_PROVIDER_COOLDOWN_SECONDS = 60
    for name, value in VALUES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(OTHER_KEY, "placeholder-value-other-zz94")
    cache.clear()
    yield settings
    cache.clear()


@pytest.fixture
def user():
    return register_user(email="pools@test.dev", password="Str0ngDevPass!42", name="P")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


def row(name="pooled", *, priority=10, pool=(SLOT1, SLOT2), slot0=SLOT0, **extra):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id=f"{name}-model",
        api_key_env_var=slot0,
        api_key_env_vars=list(pool),
        base_url=CLOUD_URL,
        priority=priority,
        **extra,
    )


class Scripted(BaseAdapter):
    """Per (provider, slot): a list of outcomes, consumed in order; an
    outcome is an `AdapterError` to raise or None (serve). Records every
    request as (provider name, key slot)."""

    script = {}
    requests = []
    built = []

    def _next(self):
        Scripted.requests.append((self.provider.name, self.key_slot))
        queue = Scripted.script.get((self.provider.name, self.key_slot), [])
        outcome = queue.pop(0) if queue else None
        if outcome is not None:
            raise outcome

    def complete(self, messages, params, *, purpose=""):
        self._next()
        return AdapterResult(text="ok", input_tokens=10, output_tokens=5, finish_reason="stop")

    def stream(self, messages, params, *, purpose=""):
        self._next()
        yield "o"
        yield "k"
        return AdapterResult(text="ok", input_tokens=10, output_tokens=5)

    def embed(self, texts, *, purpose=""):
        self._next()
        return FakeAdapter(self.provider).embed(texts, purpose=purpose)


@pytest.fixture(autouse=True)
def scripted(monkeypatch):
    Scripted.script = {}
    Scripted.requests = []
    Scripted.built = []

    def factory(provider, **kwargs):
        Scripted.built.append((provider.name, dict(kwargs)))
        return Scripted(provider, **kwargs)

    monkeypatch.setattr("ai_core.gateway.get_adapter", factory)
    return Scripted


@pytest.fixture
def no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr("ai_core.gateway.time.sleep", lambda seconds: sleeps.append(seconds))
    return sleeps


def rate_limit(retry_after=None):
    return AdapterError("rate_limit", retryable=True, retry_after=retry_after)


def complete(user, workspace, **kwargs):
    return InferenceGateway().complete("chat", MESSAGES, actor=user, workspace=workspace, **kwargs)


class CacheSpy:
    """Delegates to the real cache; records `set` timeouts."""

    def __init__(self, real):
        self.real = real
        self.sets = []

    def set(self, key, value, timeout=None):
        self.sets.append((key, value, timeout))
        return self.real.set(key, value, timeout=timeout)

    def __getattr__(self, name):
        return getattr(self.real, name)


@pytest.fixture
def cache_spy(monkeypatch):
    spy = CacheSpy(cache)
    monkeypatch.setattr(pools, "cache", spy)
    return spy


# --- the name rule ------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["OPENAI_API_KEY", "OPENAI_API_KEY_2", "OPENROUTER_API_KEY_12", "MY_VENDOR_KEY", "X_KEY_1"],
)
def test_valid_pool_names(name):
    assert pools.name_error(name) == ""


@pytest.mark.parametrize(
    "name",
    [
        "",
        "openai_api_key",
        "OPENAI_TOKEN",
        "OPENAI_API_KEY_123",
        "OPENAI_API_KEYS",
        "1OPENAI_API_KEY",
        "OPENAI-API-KEY",
        "OPENAI_API_KEY ",
        "_API_KEY",
        "A" * 100 + "_API_KEY",
    ],
)
def test_malformed_pool_names_are_refused(name):
    assert pools.name_error(name)


@pytest.mark.parametrize(
    "name",
    [
        "DJANGO_SECRET_KEY",
        "DATABASE_KEY",
        "POSTGRES_API_KEY",
        "REDIS_KEY",
        "CELERY_API_KEY",
        "SECRET_KEY",
        "FRIDAY_CREDENTIAL_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_API_KEY",
        "SSH_KEY",
        "AGE_KEY",
        "FRIDAY_OTHER_API_KEY",
        "NODE_SIGNING_KEY",
        "MINIO_SECRET_KEY",
    ],
)
def test_denied_prefixes_are_refused(name):
    assert pools.name_error(name).startswith("denied prefix")


def test_pool_errors_cover_duplicates_size_and_slot0():
    assert pools.pool_errors(SLOT0, [SLOT1, SLOT2]) == []
    assert any("duplicate" in e for e in pools.pool_errors(SLOT0, [SLOT1, SLOT1]))
    assert any("duplicate" in e for e in pools.pool_errors(SLOT0, [SLOT0]))
    too_many = [f"POOLTEST_API_KEY_{n}" for n in range(2, 10)]
    assert any("at most 8" in e for e in pools.pool_errors(SLOT0, too_many))


def test_a_refused_pool_name_is_never_read(monkeypatch):
    """A name edited into the database that fails the rule is skipped at
    call time: the gateway never reads DJANGO_SECRET_KEY as a provider key."""
    monkeypatch.setenv("DJANGO_SECRET_KEY", "placeholder-django-secret")
    monkeypatch.delenv(SLOT0)
    provider = row(pool=["DJANGO_SECRET_KEY"])
    assert pools.slot_names(provider) == [(0, SLOT0)]
    assert pools.has_key(provider) is False
    adapter = OpenAICompatibleAdapter(provider, key_slot=1)
    with pytest.raises(AdapterError) as info:
        adapter._api_key()
    assert info.value.error_type == "auth_error"
    assert "placeholder-django-secret" not in str(info.value)
    assert "DJANGO_SECRET_KEY" not in str(info.value)


def test_slot_numbers_are_positions_and_capped_at_eight():
    provider = row(pool=["DJANGO_SECRET_KEY", SLOT1])
    assert pools.slot_names(provider) == [(0, SLOT0), (2, SLOT1)]
    many = row(name="many", pool=[f"POOLTEST_API_KEY_{n}" for n in range(2, 12)])
    assert [slot for slot, _ in pools.slot_names(many)] == list(range(8))


# --- the audited command ------------------------------------------------------


def _pool_audits():
    return list(AuditLog.objects.filter(action="ai_core.provider_key_pool_changed"))


def test_set_provider_key_pool_sets_names_and_audits_without_values():
    provider = row(pool=[])
    out = StringIO()
    call_command("set_provider_key_pool", provider.name, SLOT1, SLOT2, stdout=out)
    provider.refresh_from_db()
    assert provider.api_key_env_vars == [SLOT1, SLOT2]
    (audit,) = _pool_audits()
    assert audit.metadata["requested"] == [SLOT1, SLOT2]
    assert audit.metadata["changed"] is True and audit.metadata["refused"] is False
    assert audit.metadata["pool_size"] == 3
    dumped = json.dumps(audit.metadata) + out.getvalue()
    for value in VALUES.values():
        assert value not in dumped
    # Test-only names are not in PROVIDER_KEY_ENV_VARS: the command says so.
    assert "Note:" in out.getvalue()
    # The conventional names are guarded in tests: no note.
    conventional = StringIO()
    call_command("set_provider_key_pool", provider.name, "OPENAI_API_KEY_2", stdout=conventional)
    assert "Note:" not in conventional.getvalue()


def test_set_provider_key_pool_notes_unguarded_names():
    provider = row(pool=[])
    out = StringIO()
    call_command("set_provider_key_pool", provider.name, "VENDOR_WORK_API_KEY", stdout=out)
    assert "Note:" in out.getvalue() and "VENDOR_WORK_API_KEY" in out.getvalue()


@pytest.mark.parametrize(
    "names",
    [
        ["DJANGO_SECRET_KEY"],
        ["FRIDAY_CREDENTIAL_KEY"],
        ["not_a_key"],
        [SLOT0],
        [SLOT1, SLOT1],
        [f"POOLTEST_API_KEY_{n}" for n in range(2, 10)],
    ],
)
def test_set_provider_key_pool_refuses_bad_names_and_audits_the_refusal(names):
    provider = row(pool=[SLOT1])
    with pytest.raises(CommandError, match="refused"):
        call_command("set_provider_key_pool", provider.name, *names, stdout=StringIO())
    provider.refresh_from_db()
    assert provider.api_key_env_vars == [SLOT1]
    (audit,) = _pool_audits()
    assert audit.metadata["refused"] is True and audit.metadata["changed"] is False


def test_set_provider_key_pool_clear_unchanged_and_errors():
    provider = row()
    call_command("set_provider_key_pool", provider.name, "--clear", stdout=StringIO())
    provider.refresh_from_db()
    assert provider.api_key_env_vars == []
    out = StringIO()
    call_command("set_provider_key_pool", provider.name, "--clear", stdout=out)
    assert "(unchanged)" in out.getvalue()
    assert len(_pool_audits()) == 2
    with pytest.raises(CommandError):
        call_command("set_provider_key_pool", provider.name, stdout=StringIO())
    with pytest.raises(CommandError):
        call_command("set_provider_key_pool", provider.name, SLOT1, "--clear", stdout=StringIO())
    with pytest.raises(CommandError, match="No ModelProvider"):
        call_command("set_provider_key_pool", "nope", SLOT1, stdout=StringIO())


def test_set_provider_key_pool_refuses_a_fake_row():
    fake = ModelProvider.objects.create(
        name="fake-x", provider_type=ModelProvider.ProviderType.FAKE, model_id="f"
    )
    with pytest.raises(CommandError, match="fake row"):
        call_command("set_provider_key_pool", fake.name, SLOT1, stdout=StringIO())


def test_admin_shows_the_pool_read_only_and_checks_a_new_slot0_name():
    from django.contrib.admin.sites import site

    from ai_core.admin import ModelProviderForm

    assert "api_key_env_vars" in site._registry[ModelProvider].readonly_fields
    form = ModelProviderForm(data={"api_key_env_var": "DJANGO_SECRET_KEY"})
    form.is_valid()
    assert "api_key_env_var" in form.errors
    existing = row(slot0="LEGACY_TOKEN")
    kept = ModelProviderForm(
        data={"api_key_env_var": "LEGACY_TOKEN"},
        instance=existing,
        initial={"api_key_env_var": "LEGACY_TOKEN"},
    )
    kept.is_valid()
    assert "api_key_env_var" not in kept.errors


# --- adapters: key slot and Retry-After ----------------------------------------


def test_api_key_reads_the_slots_env_var():
    provider = row()
    assert OpenAICompatibleAdapter(provider)._api_key() == VALUES[SLOT0]
    assert OpenAICompatibleAdapter(provider, key_slot=1)._api_key() == VALUES[SLOT1]
    assert OpenAICompatibleAdapter(provider, key_slot=2)._api_key() == VALUES[SLOT2]
    with pytest.raises(AdapterError) as info:
        OpenAICompatibleAdapter(provider, key_slot=5)._api_key()
    assert info.value.error_type == "auth_error"


def test_get_adapter_passes_the_slot():
    provider = row()
    assert get_adapter(provider).key_slot == 0
    assert get_adapter(provider, key_slot=2).key_slot == 2


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"retry-after": "7"}, 7.0),
        ({"retry-after": "2.5"}, 2.5),
        ({"retry-after-ms": "1500"}, 1.5),
        ({"retry-after-ms": "bad", "retry-after": "3"}, 3.0),
        ({"retry-after": "-1"}, None),
        ({"retry-after": "soon"}, None),
        ({"retry-after": "nan"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_parse_retry_after(headers, expected):
    assert parse_retry_after(headers) == expected


def test_parse_retry_after_http_date():
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    later = format_datetime(now + timedelta(seconds=30), usegmt=True)
    assert parse_retry_after({"retry-after": later}, now=now) == 30.0
    earlier = format_datetime(now - timedelta(seconds=30), usegmt=True)
    assert parse_retry_after({"retry-after": earlier}, now=now) == 0.0


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("openai_compatible", 7.0),
        ("openai_compatible_ms", 1.5),
        ("openai_compatible_no_header", None),
    ],
)
def test_openai_compatible_429_carries_retry_after(monkeypatch, case, expected):
    shape = FIXTURE[case]

    def handler(request):
        return httpx.Response(shape["status"], headers=shape["headers"], json=shape["body"])

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))
    adapter = OpenAICompatibleAdapter(row(), key_slot=1)
    with pytest.raises(AdapterError) as info:
        adapter.complete(MESSAGES, {})
    assert info.value.error_type == "rate_limit" and info.value.retryable is True
    assert info.value.retry_after == expected
    assert VALUES[SLOT1] not in str(info.value)


def test_openai_compatible_sends_the_slots_key(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization", ""))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))
    OpenAICompatibleAdapter(row(), key_slot=2).complete(MESSAGES, {})
    assert seen == [f"Bearer {VALUES[SLOT2]}"]


def test_anthropic_429_carries_retry_after():
    shape = FIXTURE["anthropic"]
    response = httpx.Response(
        shape["status"],
        headers=shape["headers"],
        json=shape["body"],
        request=httpx.Request("POST", "https://anthropic.example.test/v1/messages"),
    )
    exc = anthropic.RateLimitError("rate limited", response=response, body=shape["body"])
    error = anthropic_wrap_error(exc)
    assert error.error_type == "rate_limit" and error.retry_after == 12.0


@pytest.mark.parametrize(
    ("error_type", "retry_after", "expected"),
    [
        ("rate_limit", None, 60),
        ("rate_limit", 0, 60),
        ("rate_limit", 7, 7),
        ("rate_limit", 1.2, 2),
        ("rate_limit", 300, 300),
        ("rate_limit", 9999, 300),
        ("auth_error", None, 3600),
        ("auth_error", 5, 3600),
    ],
)
def test_cooldown_seconds(error_type, retry_after, expected):
    assert pools.cooldown_seconds(error_type, retry_after) == expected


# --- gateway: eligibility and stickiness --------------------------------------


def test_eligible_with_only_slot_two_set(monkeypatch, user, workspace, scripted):
    monkeypatch.delenv(SLOT0)
    monkeypatch.delenv(SLOT1)
    row()
    result = complete(user, workspace)
    assert result.usage.context_report["key_slot"] == 2
    assert scripted.requests == [("pooled", 2)]


def test_no_slot_set_means_ineligible(monkeypatch):
    for name in VALUES:
        monkeypatch.delenv(name)
    row()
    assert InferenceGateway().has_eligible_provider(purpose="chat") is False


def test_pool_size_one_builds_the_adapter_exactly_as_before(user, workspace, scripted):
    row(pool=[])
    result = complete(user, workspace)
    assert scripted.built == [("pooled", {"connect_timeout": 10, "read_timeout": 60})]
    assert result.usage.context_report["key_slot"] == 0
    assert "key_slot" not in result.usage.context_report["attempts"][0]


# --- gateway: 429 rotation ------------------------------------------------------


def test_429_on_slot_0_moves_to_slot_1_at_once(user, workspace, scripted, no_sleep):
    row()
    scripted.script[("pooled", 0)] = [rate_limit()]
    result = complete(user, workspace)
    assert scripted.requests == [("pooled", 0), ("pooled", 1)]
    assert no_sleep == []  # no backoff sleep on a rotation
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.attempt, r.error_type, r.context_report["key_slot"], r.is_final) for r in rows] == [
        (1, "rate_limit", 0, False),
        (2, "", 1, True),
    ]
    assert result.usage == rows[-1]
    attempts = result.usage.context_report["attempts"]
    assert [(a["key_slot"], a["error_type"]) for a in attempts] == [(0, "rate_limit"), (1, None)]


def test_selection_is_sticky_while_a_slot_cools(user, workspace, scripted):
    provider = row()
    scripted.script[("pooled", 0)] = [rate_limit(30)]
    complete(user, workspace)
    scripted.requests.clear()
    complete(user, workspace)
    assert scripted.requests == [("pooled", 1)]
    assert pools.cooling_slots(provider) == {0: "rate_limit"}
    # The cooldown ends: slot 0 is first again.
    cache.delete_many([k for k in pools_keys(provider)])
    scripted.requests.clear()
    complete(user, workspace)
    assert scripted.requests == [("pooled", 0)]


def pools_keys(provider):
    return [pools._key(provider, slot) for slot, _ in pools.slot_names(provider)]


def test_retry_after_is_honoured_and_capped(user, workspace, scripted, cache_spy):
    row()
    scripted.script[("pooled", 0)] = [rate_limit(7)]
    scripted.script[("pooled", 1)] = [rate_limit(10_000)]
    scripted.script[("pooled", 2)] = [rate_limit(None)]
    with pytest.raises(GatewayError):
        complete(user, workspace)
    timeouts = [timeout for key, _, timeout in cache_spy.sets if "key_slot_cooldown" in key]
    assert timeouts == [7, 300, 60]


def test_every_slot_cooling_moves_to_the_next_provider(user, workspace, scripted, no_sleep):
    row()
    row("backup", priority=20, pool=[], slot0=OTHER_KEY)
    for slot in (0, 1, 2):
        scripted.script[("pooled", slot)] = [rate_limit()]
    result = complete(user, workspace)
    assert scripted.requests == [("pooled", 0), ("pooled", 1), ("pooled", 2), ("backup", 0)]
    assert no_sleep == []
    assert result.usage.provider.name == "backup"
    assert ModelUsage.objects.count() == 4
    # The next call skips the cooling pool without a request or a row.
    scripted.requests.clear()
    result = complete(user, workspace)
    assert scripted.requests == [("backup", 0)]
    assert {"provider": "pooled", "skipped": "key_cooldown"} in result.usage.context_report[
        "attempts"
    ]


def test_every_slot_cooling_with_no_other_provider_fails_with_one_row(user, workspace, scripted):
    provider = row()
    for slot in (0, 1, 2):
        pools.cool_slot(provider, slot, "rate_limit", 60)
    with pytest.raises(GatewayError) as info:
        complete(user, workspace)
    assert info.value.error_type == "rate_limit"
    assert scripted.requests == []
    final = ModelUsage.objects.get()
    assert final.is_final and final.error_type == "rate_limit"
    assert final.routing_reason == "keys_cooling" and final.provider is None


def test_auth_error_cools_one_slot_for_an_hour_and_continues(
    user, workspace, scripted, cache_spy, no_sleep
):
    provider = row()
    scripted.script[("pooled", 0)] = [AdapterError("auth_error", retryable=False)]
    result = complete(user, workspace)
    assert scripted.requests == [("pooled", 0), ("pooled", 1)]
    assert result.usage.context_report["key_slot"] == 1
    assert pools.cooling_slots(provider) == {0: "auth_error"}
    assert [t for k, _, t in cache_spy.sets if "key_slot_cooldown" in k] == [3600]
    assert no_sleep == []


def test_other_retryable_errors_keep_retry_and_backoff_on_the_same_slot(
    user, workspace, scripted, no_sleep
):
    provider = row()
    scripted.script[("pooled", 0)] = [AdapterError("timeout", retryable=True)] * 2
    result = complete(user, workspace)
    assert scripted.requests == [("pooled", 0)] * 3
    assert len(no_sleep) == 2
    assert result.usage.context_report["key_slot"] == 0
    assert pools.cooling_slots(provider) == {}


def test_a_rotation_gets_a_fresh_retry_budget(user, workspace, scripted, no_sleep):
    row()
    scripted.script[("pooled", 0)] = [AdapterError("timeout", retryable=True), rate_limit()]
    scripted.script[("pooled", 1)] = [AdapterError("timeout", retryable=True)] * 2
    result = complete(user, workspace)
    assert scripted.requests == [("pooled", 0)] * 2 + [("pooled", 1)] * 3
    assert len(no_sleep) == 3  # backoff only for the timeouts
    assert result.usage.attempt == 5 and result.usage.context_report["key_slot"] == 1


def test_pool_size_one_keeps_todays_429_retry_on_the_same_key(user, workspace, scripted, no_sleep):
    provider = row(pool=[])
    scripted.script[("pooled", 0)] = [rate_limit(5)] * 3
    with pytest.raises(GatewayError) as info:
        complete(user, workspace)
    assert info.value.error_type == "rate_limit"
    assert scripted.requests == [("pooled", 0)] * 3
    assert len(no_sleep) == 3  # exactly the old loop
    assert pools.cooling_slots(provider) == {}
    assert ModelUsage.objects.count() == 3


def test_streaming_rotates_before_the_first_chunk(user, workspace, scripted, no_sleep):
    row()
    scripted.script[("pooled", 0)] = [rate_limit()]
    chunks = list(
        InferenceGateway().complete("chat", MESSAGES, actor=user, workspace=workspace, stream=True)
    )
    assert "".join(chunks) == "ok"
    assert scripted.requests == [("pooled", 0), ("pooled", 1)]
    final = ModelUsage.objects.get(is_final=True)
    assert final.context_report["key_slot"] == 1 and final.success


def test_embed_rotates_too(user, workspace, scripted):
    row(capability=ModelProvider.Capability.EMBEDDING, dimension=8)
    scripted.script[("pooled", 0)] = [rate_limit()]
    result = InferenceGateway().embed("memory.embedding", ["a"], actor=user, workspace=workspace)
    assert result.usage.context_report["key_slot"] == 1


# --- interaction with routing cooldowns ------------------------------------------


def test_a_rotated_429_is_not_a_provider_failure(settings, user, workspace, scripted):
    settings.AI_PROVIDER_FAILURE_THRESHOLD = 1
    provider = row()
    scripted.script[("pooled", 0)] = [rate_limit()]
    complete(user, workspace)
    assert routing.cooling_ids([provider.pk]) == set()


def test_a_pool_running_dry_counts_once(settings, user, workspace, scripted):
    settings.AI_PROVIDER_FAILURE_THRESHOLD = 1
    provider = row()
    row("backup", priority=20, pool=[], slot0=OTHER_KEY)
    for slot in (0, 1, 2):
        scripted.script[("pooled", slot)] = [rate_limit()]
    with mock.patch("ai_core.gateway.routing.note_failure") as note:
        complete(user, workspace)
    assert [c.args[0].pk for c in note.call_args_list] == [provider.pk]


def test_chain_walks_past_a_dry_pool(settings, user, workspace, scripted):
    settings.AI_ROUTING_CHAINS = {"chat": ["pooled", "backup"]}
    row()
    row("backup", priority=20, pool=[], slot0=OTHER_KEY)
    for slot in (0, 1, 2):
        scripted.script[("pooled", slot)] = [rate_limit()]
    result = complete(user, workspace)
    assert result.usage.provider.name == "backup"
    assert result.usage.routing_reason == "chain:1"


# --- interaction with reservations (metered attempts) ----------------------------


def test_every_metered_slot_attempt_is_its_own_reserved_row(user, workspace, scripted):
    AIBudget.objects.create(name="chat", purposes=["chat"], monthly_limit_usd=Decimal("50"))
    row(
        input_price_per_mtok=Decimal("1"),
        output_price_per_mtok=Decimal("2"),
        max_output_tokens=100,
    )
    scripted.script[("pooled", 0)] = [rate_limit()]
    complete(user, workspace)
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [r.context_report["key_slot"] for r in rows] == [0, 1]
    assert all("reserved_estimate_usd" in r.context_report for r in rows)
    assert rows[0].estimated_cost == 0 and rows[0].error_type == "rate_limit"
    assert not ModelUsage.objects.filter(error_type="in_flight").exists()


def test_a_budget_refusal_does_not_rotate(user, workspace, scripted):
    AIBudget.objects.create(name="chat", purposes=["chat"], monthly_limit_usd=Decimal("0.000001"))
    row(
        input_price_per_mtok=Decimal("100"),
        output_price_per_mtok=Decimal("100"),
        max_output_tokens=1000,
    )
    with pytest.raises(BudgetExceeded):
        complete(user, workspace)
    assert scripted.requests == []


# --- key-slot pins (preflight --pool-calls) --------------------------------------


def test_only_key_slot_pins_one_slot_ignoring_cooldown(user, workspace, scripted):
    provider = row()
    pools.cool_slot(provider, 2, "rate_limit", 60)
    result = complete(user, workspace, only_provider="pooled", only_key_slot=2)
    assert scripted.requests == [("pooled", 2)]
    assert result.usage.context_report["key_slot"] == 2
    assert result.usage.routing_reason == "pinned"


def test_a_pinned_slot_never_rotates(user, workspace, scripted):
    row()
    scripted.script[("pooled", 1)] = [rate_limit()] * 3
    with pytest.raises(GatewayError):
        complete(user, workspace, only_provider="pooled", only_key_slot=1)
    assert set(scripted.requests) == {("pooled", 1)}


def test_only_key_slot_needs_a_provider_pin(user, workspace):
    row()
    with pytest.raises(ValueError):
        complete(user, workspace, only_key_slot=1)
    with pytest.raises(ValueError):
        complete(user, workspace, only_provider="pooled", only_key_slot=9)


# --- keys never leak ----------------------------------------------------------------


def test_no_key_value_in_rows_logs_audit_or_exceptions(user, workspace, scripted, caplog):
    caplog.set_level(logging.DEBUG)
    provider = row()
    call_command("set_provider_key_pool", provider.name, SLOT1, SLOT2, stdout=StringIO())
    scripted.script[("pooled", 0)] = [rate_limit(), AdapterError("auth_error", retryable=False)]
    scripted.script[("pooled", 1)] = [AdapterError("auth_error", retryable=False)]
    scripted.script[("pooled", 2)] = [rate_limit()]
    with pytest.raises(GatewayError) as info:
        complete(user, workspace)
    blob = " ".join(
        [
            str(info.value),
            caplog.text,
            json.dumps([r.context_report for r in ModelUsage.objects.all()]),
            json.dumps([a.metadata for a in AuditLog.objects.all()]),
        ]
    )
    for value in VALUES.values():
        assert value not in blob


# --- cost correction uses the attempt's slot -----------------------------------------


def test_cost_correction_uses_the_rows_key_slot(user, workspace):
    from ai_core.tasks import apply_cost_correction

    provider = row()
    usage = ModelUsage.objects.create(
        workspace=workspace,
        provider=provider,
        purpose="chat",
        context_report={
            "cost_source": "configured_price",
            "generation_id": "gen-1",
            "key_slot": 2,
        },
    )
    adapter = mock.Mock()
    adapter.generation_cost.return_value = Decimal("0.01")
    with mock.patch("ai_core.tasks.get_adapter", return_value=adapter) as factory:
        assert apply_cost_correction(usage.pk) == "corrected"
    assert factory.call_args.kwargs == {"key_slot": 2}


# --- branch 3 review follow-ups ----------------------------------------------------


@pytest.mark.parametrize("name", ["OPENAI_API_KEY\n", "POOLTEST_API_KEY_2\n", "SSH_KEY\n"])
def test_a_trailing_newline_never_passes_the_name_rule(name):
    """`re.match` with `$` accepts a name ending in "\\n"; the rule uses
    fullmatch, so such a name is malformed (never read, never stored)."""
    assert pools.name_error(name) == "must match [A-Z][A-Z0-9_]*_(API_KEY|KEY)(_<n>)?"
    assert pools.pool_errors(SLOT0, [name])


@pytest.mark.parametrize("name", ["CODEX_API_KEY", "CODEX_API_KEY_2", "HARNESS_GIT_KEY"])
def test_the_harness_credentials_are_denied(name):
    assert pools.name_error(name).startswith("denied prefix")


def test_voice_api_key_stays_a_valid_provider_key_name():
    # VOICE_API_KEY is the local speech rows' slot-0 placeholder: its pool
    # names follow the `<slot-0>_<n>` convention and stay allowed.
    for name in ("VOICE_API_KEY", "VOICE_API_KEY_2"):
        assert pools.name_error(name) == ""


class _MidStream(BaseAdapter):
    """Yields one chunk, then fails with `error` (a mid-stream answer)."""

    error = None

    def stream(self, messages, params, *, purpose=""):
        yield "o"
        raise _MidStream.error


def _stream_until_error(user, workspace):
    with mock.patch("ai_core.gateway.get_adapter", side_effect=lambda p, **kw: _MidStream(p, **kw)):
        stream = InferenceGateway().complete(
            "chat", MESSAGES, actor=user, workspace=workspace, stream=True
        )
        assert next(stream) == "o"
        with pytest.raises(GatewayError) as info:
            next(stream)
    return info.value


@pytest.mark.parametrize("error_type", ["rate_limit", "auth_error"])
def test_a_rotating_error_mid_stream_cools_the_slot_and_stays_terminal(user, workspace, error_type):
    provider = row()
    _MidStream.error = AdapterError(
        error_type, retryable=error_type == "rate_limit", retry_after=12
    )
    error = _stream_until_error(user, workspace)
    assert error.error_type == error_type
    assert pools.cooling_slots(provider) == {0: error_type}
    # Terminal: one attempt row, the final one, no rotation mid-stream.
    final = ModelUsage.objects.get()
    assert final.is_final and final.error_type == error_type
    # The next call starts on the next usable slot.
    assert pools.pick_slot(provider) == 1


def test_a_mid_stream_error_on_a_row_without_a_pool_cools_nothing(user, workspace):
    provider = row(pool=[])
    _MidStream.error = AdapterError("rate_limit", retryable=True)
    _stream_until_error(user, workspace)
    assert pools.cooling_slots(provider) == {}


def test_a_non_rotating_error_mid_stream_cools_nothing(user, workspace):
    provider = row()
    _MidStream.error = AdapterError("provider_error", retryable=True)
    _stream_until_error(user, workspace)
    assert pools.cooling_slots(provider) == {}

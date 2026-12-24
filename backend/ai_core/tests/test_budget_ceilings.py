"""Phase 19 branch 1b (ADR-023 D3/D4): metered rows, ceilings, effective
output caps, per-attempt budget reservations, reported chat cost, the
stale-attempt beat and `seed_ai_defaults --fill-ceilings`.

Ordinary tests: the reservation alias is `default` here
(config/settings/test.py), so these exercise the ACCOUNTING on the test's
own connection; the production isolation (an independent commit on a second
connection) is covered only by `test_reservations_db.py`. Mock adapters or
`httpx.MockTransport` with a hand-written fixture only -- no SDK call, no
network, no provider key."""

import copy
import json
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

import httpx
import pytest
from django.conf import settings as django_settings
from django.core.management import call_command
from django.utils import timezone

from accounts.services import register_user
from ai_core import budgets, metering, reservations
from ai_core.adapters.anthropic import DEFAULT_MAX_TOKENS, AnthropicAdapter
from ai_core.adapters.base import (
    AdapterError,
    AdapterResult,
    EmbedAdapterResult,
    SynthesizeAdapterResult,
)
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from ai_core.tasks import apply_cost_correction, close_stale_attempts
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_BUDGET_KEY"
MESSAGES = [{"role": "user", "content": "x" * 40}]  # 10 estimated input tokens
BUDGETED = "test.budgeted"
FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_chat_completion.json"


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")
    return settings


@pytest.fixture
def user():
    return register_user(email="budget@test.dev", password="Str0ngDevPass!42", name="B")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


def cloud(name, *, priority, capability=ModelProvider.Capability.CHAT, **extra):
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "model_id": f"{name}-model",
        "api_key_env_var": KEY_ENV,
        "base_url": "https://cloud.example.test/v1",
        "locality": ModelProvider.Locality.CLOUD,
    }
    fields.update(extra)
    return ModelProvider.objects.create(
        name=name, priority=priority, capability=capability, **fields
    )


def fake(name="fake-local", *, priority=50, capability=ModelProvider.Capability.CHAT):
    return ModelProvider.objects.create(
        name=name,
        priority=priority,
        capability=capability,
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake-1",
        personal_data_allowed=True,
    )


def budget(limit, *, purposes=(BUDGETED,), name="testcap"):
    return AIBudget.objects.create(
        name=name, purposes=list(purposes), monthly_limit_usd=Decimal(limit)
    )


def ok(text="ok", **extra):
    return AdapterResult(text=text, input_tokens=10, output_tokens=5, finish_reason="stop", **extra)


def adapters(mapping):
    return mock.patch("ai_core.gateway.get_adapter", side_effect=lambda p, **kw: mapping[p.name])


def complete(purpose=BUDGETED, **kwargs):
    return InferenceGateway().complete(purpose, MESSAGES, **kwargs)


# --- effective output caps (D4) and the request shape ---


def _anthropic_row(**extra):
    return ModelProvider(
        name="a", provider_type="anthropic", model_id="claude-x", api_key_env_var=KEY_ENV, **extra
    )


def test_anthropic_request_is_unchanged_and_its_cap_is_the_default():
    adapter = AnthropicAdapter(_anthropic_row(max_output_tokens=50))
    params = {}
    assert adapter._request_kwargs(MESSAGES, params)["max_tokens"] == DEFAULT_MAX_TOKENS == 1024
    assert adapter.effective_max_output_tokens(params) == 1024
    assert adapter.effective_max_output_tokens({"max_tokens": 77}) == 77
    assert params == {}


def _openai_request(monkeypatch, provider, params):
    captured = []

    def handler(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, json=json.loads(FIXTURE.read_text()))

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))
    result = OpenAICompatibleAdapter(provider).complete(MESSAGES, params)
    return captured[0], result


def _openai_row(**extra):
    return ModelProvider(
        name="o",
        provider_type="openai_compatible",
        model_id="m-1",
        base_url="https://cloud.example.test/v1",
        api_key_env_var=KEY_ENV,
        **extra,
    )


def test_openai_request_without_row_cap_is_byte_identical_to_before(monkeypatch):
    params = {"temperature": 0}
    body, _ = _openai_request(monkeypatch, _openai_row(), params)
    assert body == {"model": "m-1", "messages": MESSAGES, "temperature": 0}
    assert OpenAICompatibleAdapter(_openai_row()).effective_max_output_tokens(params) is None


def test_openai_row_cap_is_sent_only_when_the_caller_sent_none(monkeypatch):
    row = _openai_row(max_output_tokens=300)
    params = {}
    snapshot = copy.deepcopy(params)
    body, _ = _openai_request(monkeypatch, row, params)
    assert body["max_tokens"] == 300
    assert params == snapshot  # never mutated
    caller = {"max_tokens": 20}
    body, _ = _openai_request(monkeypatch, row, caller)
    assert body["max_tokens"] == 20
    assert caller == {"max_tokens": 20}
    adapter = OpenAICompatibleAdapter(row)
    assert adapter.effective_max_output_tokens({}) == 300
    assert adapter.effective_max_output_tokens({"max_tokens": 20}) == 20


def test_reported_chat_cost_parsed_from_the_documented_shape(monkeypatch):
    _, result = _openai_request(monkeypatch, _openai_row(), {})
    assert result.reported_cost == Decimal("0.0000435")
    assert result.generation_id == "gen-1765000000-AbCdEfGhIjKlMnOp"
    assert (result.input_tokens, result.output_tokens) == (12, 3)


@pytest.mark.parametrize("cost", ["not-a-number", -1, True, None, {"x": 1}])
def test_malformed_or_absent_cost_falls_back_to_configured(monkeypatch, cost):
    body = json.loads(FIXTURE.read_text())
    body["id"] = "chatcmpl-123"  # not an OpenRouter generation id
    if cost is None:
        del body["usage"]["cost"]
    else:
        body["usage"]["cost"] = cost
    monkeypatch.setattr(
        OpenAICompatibleAdapter,
        "http_transport",
        httpx.MockTransport(lambda request: httpx.Response(200, json=body)),
    )
    result = OpenAICompatibleAdapter(_openai_row()).complete(MESSAGES, {})
    assert result.reported_cost is None
    assert result.generation_id == ""


# --- metered rows and the ceiling rule (D3) ---


def test_metered_means_cloud_or_priced():
    local = ModelProvider(
        name="l",
        provider_type="openai_compatible",
        base_url="http://127.0.0.1:11434/v1",
        locality="local",
    )
    assert not metering.is_metered(local)
    local.input_price_per_mtok = Decimal("1")
    assert metering.is_metered(local)
    assert metering.is_metered(_openai_row())
    assert not metering.is_metered(ModelProvider(name="f", provider_type="fake"))


def test_estimate_uses_max_of_price_and_ceiling():
    row = _openai_row(
        input_price_per_mtok=Decimal("2"),
        ceiling_input_price_per_mtok=Decimal("1"),
        ceiling_output_price_per_mtok=Decimal("10"),
        max_output_tokens=1000,
    )
    assert metering.estimate_prices(row) == (Decimal("2"), Decimal("10"))
    estimate = metering.token_estimate(row, capability="chat", input_tokens=500)
    assert estimate == Decimal("0.011000")  # 500*2/1e6 + 1000*10/1e6


@pytest.mark.usefixtures("no_total_budget")
def test_no_ceiling_row_is_skipped_for_a_budgeted_purpose_and_served_otherwise(user, workspace):
    cloud("cloudy", priority=1, max_output_tokens=100)  # metered, no price, no ceiling
    fake(priority=2)
    budget("1")
    cloudy, local = mock.Mock(), mock.Mock()
    cloudy.complete.return_value = ok("cloud")
    local.complete.return_value = ok("local")
    with adapters({"cloudy": cloudy, "fake-local": local}):
        budgeted = complete(actor=user, workspace=workspace)
        unbudgeted = complete("chat", actor=user, workspace=workspace)
    assert budgeted.text == "local"
    assert {"provider": "cloudy", "skipped": "no_ceiling"} in budgeted.usage.context_report[
        "attempts"
    ]
    assert unbudgeted.text == "cloud"
    assert cloudy.complete.call_count == 1


@pytest.mark.usefixtures("no_total_budget")
def test_unknown_output_cap_is_treated_like_no_ceiling(user, workspace):
    cloud("capless", priority=1, ceiling_input_price_per_mtok=Decimal("1"))
    budget("1")
    adapter = mock.Mock()
    with adapters({"capless": adapter}), pytest.raises(GatewayError):
        complete(actor=user, workspace=workspace)
    adapter.complete.assert_not_called()
    row = ModelUsage.objects.get()
    assert row.error_type == "no_provider"
    assert row.context_report["attempts"] == [{"provider": "capless", "skipped": "no_ceiling"}]
    assert not InferenceGateway().has_eligible_provider(purpose=BUDGETED)
    assert InferenceGateway().has_eligible_provider(purpose="chat")


def test_embedding_row_without_price_or_ceiling_is_skipped(user, workspace):
    cloud("emb", priority=1, capability="embedding")
    budget("1", purposes=("memory.retrieval",))
    adapter = mock.Mock()
    with adapters({"emb": adapter}), pytest.raises(GatewayError):
        InferenceGateway().embed("memory.retrieval", ["a"], actor=user, workspace=workspace)
    adapter.embed.assert_not_called()


# --- per-attempt checks and reservations (D4) ---


def priced(name="priced", *, priority=1, **extra):
    fields = {
        "input_price_per_mtok": Decimal("1"),
        "output_price_per_mtok": Decimal("2"),
        "max_output_tokens": 1000,
    }
    fields.update(extra)
    return cloud(name, priority=priority, **fields)


def test_a_worst_case_that_would_break_the_cap_is_refused_before_the_call(user, workspace):
    priced()  # estimate 10*1/1e6 + 1000*2/1e6 = 0.00201
    budget("0.002")
    adapter = mock.Mock()
    with adapters({"priced": adapter}), pytest.raises(BudgetExceeded):
        complete(actor=user, workspace=workspace)
    adapter.complete.assert_not_called()
    row = ModelUsage.objects.get()
    assert (row.error_type, row.is_final, row.estimated_cost) == ("budget_exceeded", True, 0)
    assert row.routing_reason == "budget:testcap:monthly"
    assert row.context_report["attempts"] == [{"provider": "priced", "skipped": "budget:testcap"}]


def test_a_refused_primary_falls_to_an_unmetered_fallback(user, workspace):
    priced()
    fake(priority=2)
    budget("0.002")
    primary, local = mock.Mock(), mock.Mock()
    local.complete.return_value = ok("local")
    with adapters({"priced": primary, "fake-local": local}):
        result = complete(actor=user, workspace=workspace)
    primary.complete.assert_not_called()
    assert result.text == "local"
    assert result.usage.context_report["attempts"][0] == {
        "provider": "priced",
        "skipped": "budget:testcap",
    }
    assert ModelUsage.objects.count() == 1


def test_the_reservation_counts_while_in_flight_and_the_fallback_is_rechecked(user, workspace):
    """The primary's reservation is committed spend during its call; it fails
    (closed at cost 0) and the metered fallback is checked again against the
    spend including that closed row -- it fits and serves."""
    priced("first", priority=1)
    priced("second", priority=2)
    cap = budget("0.003")  # one estimate (0.00201) fits, two do not
    seen = {}

    def first_call(*args, **kwargs):
        seen["spent"] = budgets.spent(cap, "monthly")
        seen["in_flight"] = ModelUsage.objects.filter(error_type="in_flight").count()
        raise AdapterError("provider_error", retryable=False)

    first, second = mock.Mock(), mock.Mock()
    first.complete.side_effect = first_call
    second.complete.return_value = ok("second")
    with adapters({"first": first, "second": second}):
        result = complete(actor=user, workspace=workspace)
    assert seen == {"spent": Decimal("0.002010"), "in_flight": 1}
    assert result.text == "second"
    failed = ModelUsage.objects.get(provider__name="first")
    assert (failed.error_type, failed.estimated_cost, failed.is_final) == (
        "provider_error",
        0,
        False,
    )
    assert failed.context_report["reserved_estimate_usd"] == "0.002010"
    assert not ModelUsage.objects.filter(error_type="in_flight").exists()


def test_a_metered_fallback_that_does_not_fit_with_earlier_spend_is_refused(user, workspace):
    priced("first", priority=1)
    priced("second", priority=2)
    cap = budget("0.003")
    ModelUsage.objects.create(purpose=BUDGETED, estimated_cost=Decimal("0.0015"))
    first, second = mock.Mock(), mock.Mock()
    first.complete.side_effect = AdapterError("provider_error", retryable=False)
    with adapters({"first": first, "second": second}), pytest.raises(BudgetExceeded):
        complete(actor=user, workspace=workspace)
    first.complete.assert_not_called()  # 0.0015 + 0.00201 > 0.003 already
    second.complete.assert_not_called()
    assert budgets.spent(cap, "monthly") == Decimal("0.0015")


def test_served_row_keeps_its_reservation_and_configured_cost(user, workspace):
    priced()
    adapter = mock.Mock()
    adapter.complete.return_value = ok()
    with adapters({"priced": adapter}):
        result = complete(actor=user, workspace=workspace)
    row = ModelUsage.objects.get()
    assert row.pk == result.usage.pk
    assert (row.success, row.error_type, row.is_final, row.attempt) == (True, "", True, 1)
    assert row.estimated_cost == Decimal("0.000020")  # 10*1 + 5*2 per Mtok
    report = row.context_report
    assert report["reserved_estimate_usd"] == "0.002010"
    assert report["cost_source"] == "configured_price"
    assert "estimated_cost_before_correction" not in report


def test_reported_cost_above_the_reservation_keeps_the_estimate(user, workspace):
    priced()
    adapter = mock.Mock()
    adapter.complete.return_value = ok(reported_cost=Decimal("0.5"))
    with adapters({"priced": adapter}):
        complete(actor=user, workspace=workspace)
    row = ModelUsage.objects.get()
    assert row.estimated_cost == Decimal("0.5")
    assert row.context_report["cost_source"] == "provider"
    assert row.context_report["estimated_cost_before_correction"] == "0.002010"
    assert row.context_report["reserved_estimate_usd"] == "0.002010"


def test_unmetered_rows_are_written_as_before(user, workspace):
    fake(priority=1)
    with mock.patch("ai_core.gateway.reservations.reserve") as reserve:
        result = complete("chat", actor=user, workspace=workspace)
    reserve.assert_not_called()
    report = result.usage.context_report
    assert "reserved_estimate_usd" not in report and "cost_source" not in report


def test_reservation_unavailable_fails_closed_without_a_provider_call(user, workspace):
    priced()
    budget("5", purposes=("chat",))  # budgeted: fail closed
    adapter = mock.Mock()
    with (
        adapters({"priced": adapter}),
        mock.patch(
            "ai_core.gateway.reservations.reserve",
            side_effect=reservations.ReservationUnavailable("reservation"),
        ),
        pytest.raises(GatewayError) as caught,
    ):
        complete("chat", actor=user, workspace=workspace)
    assert caught.value.error_type == "reservation_unavailable"
    adapter.complete.assert_not_called()
    row = ModelUsage.objects.get()
    assert (row.error_type, row.is_final, row.provider_id, row.estimated_cost) == (
        "reservation_unavailable",
        True,
        None,
        0,
    )
    assert row.context_report["attempts"] == [{"provider": "priced", "skipped": "reservation"}]


def test_reservation_unavailable_still_serves_an_unmetered_candidate(user, workspace):
    priced()
    budget("5", purposes=("chat",))
    fake(priority=2)
    local = mock.Mock()
    local.complete.return_value = ok("local")
    with (
        adapters({"priced": mock.Mock(), "fake-local": local}),
        mock.patch(
            "ai_core.gateway.reservations.reserve",
            side_effect=reservations.ReservationUnavailable("budget_unavailable"),
        ),
    ):
        result = complete("chat", actor=user, workspace=workspace)
    assert result.text == "local"
    assert result.usage.context_report["attempts"][0] == {
        "provider": "priced",
        "skipped": "budget_unavailable",
    }


@pytest.mark.usefixtures("no_total_budget")
def test_unbudgeted_purpose_falls_back_to_reserving_on_default(user, workspace, caplog):
    """No budget covers `chat`: an unavailable alias does not skip the
    metered attempt; it is reserved and closed on `default` instead."""
    priced()
    adapter = mock.Mock()
    adapter.complete.return_value = ok("served")
    with (
        adapters({"priced": adapter}),
        mock.patch(
            "ai_core.gateway.reservations.reserve",
            side_effect=reservations.ReservationUnavailable("reservation"),
        ),
    ):
        result = complete("chat", actor=user, workspace=workspace)
    assert result.text == "served"
    row = ModelUsage.objects.get()
    assert (row.success, row.is_final, row.error_type) == (True, True, "")
    assert row.context_report["reservation_db"] == "default"
    assert row.context_report["reserved_estimate_usd"] == "0.002010"
    warnings = [r.getMessage() for r in caplog.records if "reserved on default" in r.getMessage()]
    assert len(warnings) == 1
    assert "unbudgeted purpose chat" in warnings[0]


@pytest.mark.usefixtures("no_total_budget")
def test_unbudgeted_fallback_failing_too_skips_the_attempt(user, workspace):
    priced()
    adapter = mock.Mock()
    with (
        adapters({"priced": adapter}),
        mock.patch(
            "ai_core.gateway.reservations.reserve",
            side_effect=reservations.ReservationUnavailable("reservation"),
        ),
        mock.patch(
            "ai_core.gateway.reservations.reserve_unbudgeted",
            side_effect=reservations.ReservationUnavailable("reservation"),
        ),
        pytest.raises(GatewayError),
    ):
        complete("chat", actor=user, workspace=workspace)
    adapter.complete.assert_not_called()
    assert ModelUsage.objects.get().error_type == "reservation_unavailable"


def test_streaming_client_disconnect_closes_the_reserved_row(user, workspace):
    priced()

    def stream(*args, **kwargs):
        yield "a"
        yield "b"
        return ok("ab")

    adapter = mock.Mock()
    adapter.stream.side_effect = stream
    with adapters({"priced": adapter}):
        gen = complete(actor=user, workspace=workspace, stream=True)
        assert next(gen) == "a"
        gen.close()
    row = ModelUsage.objects.get()
    assert (row.error_type, row.is_final) == ("client_disconnect", True)
    assert row.context_report["reserved_estimate_usd"] == "0.002010"


def test_streaming_error_before_the_first_chunk_closes_its_reserved_row(user, workspace):
    priced()
    fake(priority=2)

    def broken(*args, **kwargs):
        raise AdapterError("provider_error", retryable=False)
        yield  # pragma: no cover

    def good(*args, **kwargs):
        yield "ok"
        return ok("ok")

    first, local = mock.Mock(), mock.Mock()
    first.stream.side_effect = broken
    local.stream.side_effect = good
    with adapters({"priced": first, "fake-local": local}):
        assert list(complete(actor=user, workspace=workspace, stream=True)) == ["ok"]
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [r.error_type for r in rows] == ["provider_error", ""]
    assert not ModelUsage.objects.filter(error_type="in_flight").exists()


def test_a_metered_embedding_attempt_is_reserved_at_its_input_estimate(user, workspace):
    cloud("emb", priority=1, capability="embedding", input_price_per_mtok=Decimal("1"))
    adapter = mock.Mock()
    adapter.embed.return_value = EmbedAdapterResult(vectors=[[0.0]], input_tokens=3)
    with adapters({"emb": adapter}):
        InferenceGateway().embed("memory.retrieval", ["x" * 40], actor=user, workspace=workspace)
    row = ModelUsage.objects.get()
    assert row.context_report["reserved_estimate_usd"] == "0.000010"  # 10 tokens * 1/Mtok
    assert row.context_report["cost_source"] == "configured_price"


def test_a_metered_audio_attempt_is_reserved_and_corrected_with_both_figures(user, workspace):
    """Audio keeps its configured prices (no ceiling fields) but a metered
    audio attempt is reserved like any other; its later lookup correction
    keeps `estimated_cost_before_correction` next to the reservation."""
    tts = cloud(
        "tts-cloud",
        priority=1,
        capability="tts",
        personal_data_allowed=True,
        price_per_mchar=Decimal("15"),
    )
    adapter = mock.Mock()
    adapter.synthesize.return_value = SynthesizeAdapterResult(
        audio=b"RIFF", audio_seconds=1.0, generation_id="gen-t"
    )
    adapter.generation_cost.return_value = Decimal("0.01")
    with (
        adapters({"tts-cloud": adapter}),
        mock.patch("ai_core.tasks.get_adapter", return_value=adapter),
        mock.patch("ai_core.gateway.InferenceGateway._schedule_cost_correction"),
    ):
        result = InferenceGateway().synthesize("voice.tts", "x" * 1000)
        assert apply_cost_correction(result.usage.pk) == "corrected"
    row = ModelUsage.objects.get()
    assert row.provider == tts
    assert row.context_report["reserved_estimate_usd"] == "0.015000"  # 1000 chars * 15/Mchar
    assert row.context_report["estimated_cost_before_correction"] == "0.015000"
    assert row.estimated_cost == Decimal("0.01")


# --- cost correction (D3) ---


def test_a_metered_chat_row_with_a_generation_id_is_corrected(user, workspace):
    priced()
    adapter = mock.Mock()
    adapter.complete.return_value = ok(generation_id="gen-abc")
    adapter.generation_cost.return_value = Decimal("0.004")
    with (
        adapters({"priced": adapter}),
        mock.patch("ai_core.tasks.get_adapter", return_value=adapter),
        mock.patch("ai_core.gateway.InferenceGateway._schedule_cost_correction") as schedule,
    ):
        result = complete(actor=user, workspace=workspace)
        schedule.assert_called_once_with(result.usage.pk, using="default")
        assert apply_cost_correction(result.usage.pk) == "corrected"
    row = ModelUsage.objects.get()
    assert row.estimated_cost == Decimal("0.004")
    report = row.context_report
    assert report["cost_source"] == "provider_lookup"
    assert report["estimated_cost_before_correction"] == "0.000020"
    assert report["reserved_estimate_usd"] == "0.002010"


# --- stale reservations (D4) ---


def _in_flight(minutes_ago, *, estimate="0.3", call_id=None):
    row = ModelUsage.objects.create(
        purpose=BUDGETED,
        estimated_cost=Decimal(estimate),
        error_type="in_flight",
        is_final=False,
        call_id=call_id,
        context_report={"reserved_estimate_usd": estimate},
    )
    ModelUsage.objects.filter(pk=row.pk).update(
        created_at=timezone.now() - timedelta(minutes=minutes_ago)
    )
    return row


def test_the_beat_closes_stale_in_flight_rows_as_lost(settings):
    import uuid

    settings.AI_STALE_ATTEMPT_MINUTES = 20
    stale = _in_flight(25, call_id=uuid.uuid4())
    young = _in_flight(5, call_id=uuid.uuid4())
    assert close_stale_attempts() == 1
    stale.refresh_from_db()
    young.refresh_from_db()
    assert (stale.error_type, stale.estimated_cost, stale.is_final) == (
        "lost",
        Decimal("0.3"),
        True,
    )
    assert (young.error_type, young.is_final) == ("in_flight", False)


# --- test wiring ---


def test_the_reservation_alias_override_is_active_in_ordinary_tests():
    assert django_settings.AI_RESERVATION_DB_ALIAS == "default"
    assert reservations.alias() == "default"
    mirror = django_settings.DATABASES["ai_reservations"]
    assert mirror["TEST"]["MIRROR"] == "default"
    assert mirror["AUTOCOMMIT"] is True
    assert mirror["NAME"] == django_settings.DATABASES["default"]["NAME"]


def test_the_router_never_migrates_the_alias_and_relates_it_to_default():
    from ai_core.db_router import ReservationRouter

    router = ReservationRouter()
    assert router.allow_migrate("ai_reservations", "ai_core") is False
    assert router.allow_migrate("default", "ai_core") is None
    a, b = ModelUsage(), ModelUsage()
    a._state.db, b._state.db = "default", "ai_reservations"
    assert router.allow_relation(a, b) is True


# --- seed placeholders and --fill-ceilings (D3 upgrade path) ---


def test_seed_gives_placeholders_to_new_cloud_rows_only(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "placeholder")
    existing = cloud("openai-primary", priority=20)  # an install's existing row
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder")
    call_command("seed_ai_defaults", stdout=StringIO())
    existing.refresh_from_db()
    assert not existing.is_priced and existing.max_output_tokens is None
    deepseek = ModelProvider.objects.get(name="deepseek")
    assert deepseek.input_price_per_mtok == Decimal("0.6")
    assert deepseek.max_output_tokens == 4096
    assert metering.at_placeholder(deepseek)
    openrouter = ModelProvider.objects.get(name="openrouter")
    assert openrouter.ceiling_output_price_per_mtok == Decimal("75")
    assert not openrouter.is_priced


def test_fill_ceilings_dry_run_lists_rows_and_purposes_and_writes_nothing(monkeypatch):
    row = cloud("openai-primary", priority=20)
    budget("5", purposes=("chat",), name="chatcap")
    out = StringIO()
    call_command("seed_ai_defaults", "--fill-ceilings", "--dry-run", stdout=out)
    text = out.getvalue()
    assert "openai-primary (chat): budgeted purposes served: chat" in text
    assert "dry run" in text
    row.refresh_from_db()
    assert not metering.has_price_or_ceiling(row)
    assert not AuditLog.objects.filter(action="ai_core.provider_ceilings_filled").exists()


def test_fill_ceilings_fills_only_unpriced_rows_and_is_audited():
    unpriced = cloud("deepseek", priority=30)
    other = cloud("owner-added", priority=40)
    already = priced("openai-primary", priority=20, max_output_tokens=None)
    call_command("seed_ai_defaults", "--fill-ceilings", stdout=StringIO())
    unpriced.refresh_from_db()
    other.refresh_from_db()
    already.refresh_from_db()
    assert unpriced.input_price_per_mtok == Decimal("0.6")
    assert unpriced.max_output_tokens == 4096
    assert other.ceiling_input_price_per_mtok == Decimal("15")
    assert already.input_price_per_mtok == Decimal("1")
    assert already.max_output_tokens is None  # a priced row is never touched
    entry = AuditLog.objects.get(action="ai_core.provider_ceilings_filled")
    assert [r["provider"] for r in entry.metadata["rows"]] == ["deepseek", "owner-added"]


def test_fill_ceilings_writes_no_audit_row_when_nothing_was_filled():
    row = cloud("owner-added", priority=40)
    out = StringIO()
    with mock.patch("ai_core.metering.placeholder_for", return_value={}):
        call_command("seed_ai_defaults", "--fill-ceilings", stdout=out)
    assert "nothing filled" in out.getvalue()
    row.refresh_from_db()
    assert not metering.has_price_or_ceiling(row)
    assert not AuditLog.objects.filter(action="ai_core.provider_ceilings_filled").exists()


def test_dry_run_without_fill_ceilings_is_refused():
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("seed_ai_defaults", "--dry-run", stdout=StringIO())

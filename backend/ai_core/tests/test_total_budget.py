"""Phase 23 D3 (ADR-023): `total_monthly`, one budget over every gateway call.
Adapters are test doubles; no network, no key. The production isolation of a
reservation is covered in test_reservations_db.py."""

import importlib
from decimal import Decimal
from unittest import mock

import pytest
from django.conf import settings as django_settings
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.services import register_user
from ai_core import budgets, metering, pricing_report
from ai_core import gateway as gateway_module
from ai_core.adapters.base import AdapterError, AdapterResult, EmbedAdapterResult
from ai_core.exceptions import BudgetExceeded, GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway, record_external_usage
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_TOTAL_KEY"
MESSAGES = [{"role": "user", "content": "x" * 40}]
EXTERNAL = {"harness.discovery", "harness.implementation", "harness.review"}
INVENTED = "test.never_heard_of"
GATEWAY_PURPOSES = sorted(
    (set(django_settings.AI_PURPOSE_TIERS) | set(django_settings.AI_UNTIERED_PURPOSES)) - EXTERNAL
) + [INVENTED]
MIGRATION = importlib.import_module("ai_core.migrations.0028_total_monthly_budget")


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    settings.VOICE_TTS_ROUTES = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")


@pytest.fixture
def user():
    return register_user(email="total@test.dev", password="Str0ngDevPass!42", name="T")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


@pytest.fixture
def total():
    """Only the total is active, so nothing else can explain a refusal."""
    AIBudget.objects.exclude(name=budgets.TOTAL_BUDGET_NAME).update(is_active=False)
    return AIBudget.objects.get(name=budgets.TOTAL_BUDGET_NAME)


def cloud(name="cloudy", **fields):
    defaults = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "model_id": "m",
        "base_url": "https://cloud.example.test/v1",
        "api_key_env_var": KEY_ENV,
        "personal_data_allowed": True,
        "priority": 1,
        "input_price_per_mtok": Decimal("1"),
        "output_price_per_mtok": Decimal("2"),
        "price_per_audio_second": Decimal("0.001"),
        "price_per_mchar": Decimal("10"),
        "price_per_image": Decimal("0.01"),
        "max_output_tokens": 1000,
    }
    return ModelProvider.objects.create(name=name, **{**defaults, **fields})


def spend(amount, purpose="chat"):
    ModelUsage.objects.create(purpose=purpose, success=True, estimated_cost=Decimal(amount))


def call(purpose, **kwargs):
    capability = metering.purpose_capability(purpose)
    gateway = InferenceGateway()
    if capability == "embedding":
        return gateway.embed(purpose, ["hi"], **kwargs)
    if capability == "stt":
        return gateway.transcribe(purpose, b"RIFF", **kwargs)
    if capability == "tts":
        return gateway.synthesize(purpose, "merhaba", **kwargs)
    if capability == "image":
        return gateway.generate_image(purpose, "a square", **kwargs)
    return gateway.complete(purpose, MESSAGES, **kwargs)


# --- the row -----------------------------------------------------------------


def test_the_migrated_row():
    row = AIBudget.objects.get(name="total_monthly")
    assert row.purposes == ["*"]
    assert row.monthly_limit_usd == Decimal("10")
    assert (row.daily_limit_usd, row.session_limit_usd, row.is_active) == (None, None, True)


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("10", "10"),
        ("7.5", "7.5"),
        ("0", "0"),
        # Never created without a limit: anything unusable is the default.
        ("", "10"),
        (None, "10"),
        ("ten", "10"),
        ("-1", "10"),
        ("NaN", "10"),
        ("Infinity", "10"),
        ("1000000", "10"),
        ("1.00001", "10"),
    ],
)
def test_migration_and_seed_create_the_same_row_once(settings, setting, expected):
    from django.apps import apps

    settings.AI_BUDGET_TOTAL_MONTHLY_USD = setting
    created = []
    for create in (
        lambda: MIGRATION.create_budget(apps, None),
        lambda: call_command("seed_ai_defaults"),
    ):
        AIBudget.objects.filter(name="total_monthly").delete()
        create()
        row = AIBudget.objects.get(name="total_monthly")
        created.append((row.purposes, row.monthly_limit_usd, row.daily_limit_usd, row.is_active))
    assert created == [(["*"], Decimal(expected), None, True)] * 2


def test_migration_and_seed_never_overwrite_the_owners_row(settings):
    from django.apps import apps

    settings.AI_BUDGET_TOTAL_MONTHLY_USD = "10"
    AIBudget.objects.filter(name="total_monthly").update(
        monthly_limit_usd=Decimal("3"), is_active=False
    )
    MIGRATION.create_budget(apps, None)
    call_command("seed_ai_defaults")
    row = AIBudget.objects.get(name="total_monthly")
    assert (row.monthly_limit_usd, row.is_active) == (Decimal("3"), False)


# --- coverage ----------------------------------------------------------------


def test_the_total_covers_everything_but_the_three_external_purposes(total):
    assert budgets.EXTERNAL_PURPOSES == EXTERNAL
    for purpose in GATEWAY_PURPOSES:
        assert budgets.budgets_for(purpose) == [total], purpose
    for purpose in EXTERNAL:
        assert budgets.budgets_for(purpose) == [], purpose


def test_named_budgets_leave_the_total_out(total):
    assert budgets.named_budgets_for("chat") == []
    named = AIBudget.objects.create(name="narrow", purposes=["chat"], monthly_limit_usd=1)
    AIBudget.objects.create(name="off", purposes=["chat"], is_active=False)
    assert budgets.named_budgets_for("chat") == [named]
    assert set(budgets.budgets_for("chat")) == {named, total}


def test_harness_summaries_count_and_external_runs_do_not(total, workspace):
    record_external_usage(
        workspace=workspace,
        purpose="harness.implementation",
        backend="harness_cli:claude",
        input_tokens=1,
        output_tokens=1,
        estimated_cost=Decimal("50"),
        latency_ms=1,
        success=True,
    )
    assert budgets.spent(total, "monthly") == 0
    for purpose in ("harness.briefing", "harness.diff_summary", "harness.review_summary"):
        spend("1", purpose)
    spend("1", INVENTED)
    assert budgets.spent(total, "monthly") == Decimal("4")


def test_a_budget_that_names_an_external_purpose_still_covers_it(total):
    total.purposes = ["*", "harness.review"]
    total.save()
    spend("2", "harness.review")
    spend("5", "harness.discovery")
    assert budgets.budgets_for("harness.review") == [total]
    assert budgets.spent(total, "monthly") == Decimal("2")


def test_narrower_budgets_keep_working(workspace, user):
    cloud()
    AIBudget.objects.create(name="narrow", purposes=["chat"], daily_limit_usd=Decimal("1"))
    spend("1")
    with pytest.raises(BudgetExceeded) as caught:
        call("chat", actor=user, workspace=workspace)
    assert caught.value.budget == "narrow"


def test_budgeted_purposes_expands_the_star(total, settings):
    settings.AI_PURPOSE_TIERS = {"chat": "mid", "harness.briefing": "cheap"}
    listed = pricing_report.budgeted_purposes()
    assert {"chat", "harness.briefing", "ops.preflight", "memory.retrieval"} <= set(listed)
    assert not EXTERNAL & set(listed)
    assert "*" not in listed


def test_only_the_three_external_purposes_have_no_capability():
    assert {p for p in EXTERNAL if metering.purpose_capability(p) is None} == EXTERNAL
    assert metering.purpose_capability("harness.briefing") == "chat"


# --- enforcement -------------------------------------------------------------


@pytest.mark.parametrize("purpose", GATEWAY_PURPOSES)
def test_every_purpose_is_refused_once_the_total_is_spent(total, user, workspace, purpose):
    cloud(capability=metering.purpose_capability(purpose))
    spend("10", "chat.followup")
    with mock.patch("ai_core.gateway.get_adapter") as get_adapter:
        with pytest.raises(BudgetExceeded) as caught:
            call(purpose, actor=user, workspace=workspace)
    assert (caught.value.budget, caught.value.window) == ("total_monthly", "monthly")
    get_adapter.return_value.assert_not_called()
    assert not get_adapter.return_value.method_calls
    refused = ModelUsage.objects.get(error_type="budget_exceeded")
    assert (refused.purpose, refused.estimated_cost) == (purpose, 0)


def test_a_streaming_chat_is_refused_before_any_chunk(total, user, workspace):
    cloud()
    spend("10")
    with pytest.raises(BudgetExceeded):
        InferenceGateway().complete("chat", MESSAGES, actor=user, workspace=workspace, stream=True)


@pytest.mark.parametrize("stream", [False, True])
def test_a_chat_that_could_pass_the_limit_is_not_sent(total, user, workspace, stream):
    cloud()  # worst case 0.00201
    spend("9.998")
    adapter = mock.Mock()
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        with pytest.raises(BudgetExceeded) as caught:
            result = InferenceGateway().complete(
                "chat", MESSAGES, actor=user, workspace=workspace, stream=stream
            )
            list(result)
    assert caught.value.budget == "total_monthly"
    assert adapter.method_calls == []


def test_an_embedding_that_could_pass_the_limit_is_not_sent(total, user, workspace):
    cloud(capability="embedding", input_price_per_mtok=Decimal("100000"))
    spend("9.99")
    adapter = mock.Mock()
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        with pytest.raises(BudgetExceeded):
            call("memory.retrieval", actor=user, workspace=workspace)
    assert adapter.method_calls == []


def test_calls_that_cost_nothing_are_never_refused(total, user, workspace):
    total.monthly_limit_usd = 0
    total.save()
    spend("99")
    fake = {
        "provider_type": ModelProvider.ProviderType.FAKE,
        "model_id": "fake",
        "personal_data_allowed": True,
    }
    ModelProvider.objects.create(name="fake-chat", **fake)
    ModelProvider.objects.create(name="fake-embed", capability="embedding", dimension=4, **fake)
    local = cloud(
        "local",
        base_url="http://127.0.0.1:11434/v1",
        locality="local",
        capability="embedding",
        priority=0,
        **{f: 0 for f in ("input_price_per_mtok", "output_price_per_mtok")},
        **{f: 0 for f in ("price_per_audio_second", "price_per_mchar", "price_per_image")},
    )
    assert call("chat", actor=user, workspace=workspace).usage.success
    adapter = mock.Mock()
    adapter.embed.return_value = EmbedAdapterResult(vectors=[[0.1]], input_tokens=1)
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        assert call("memory.retrieval", actor=user, workspace=workspace).usage.provider == local


@pytest.mark.parametrize("local_fails", [False, True])
@pytest.mark.parametrize("stream", [False, True])
def test_a_spent_total_never_stops_a_free_first_choice(total, user, workspace, local_fails, stream):
    """A paid fallback must not take the free primary away at the end of the
    month; and if the free row fails, the paid one is still never called."""
    spend("10")
    ModelProvider.objects.create(
        name="fake-chat",
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake",
        priority=0,
    )
    cloud(priority=1)
    paid, broken = mock.Mock(), mock.Mock()
    broken.complete.side_effect = AdapterError("provider_error", retryable=False)
    broken.stream.side_effect = AdapterError("provider_error", retryable=False)
    real = gateway_module.get_adapter

    def adapter_for(provider, **kwargs):
        if provider.name == "cloudy":
            return paid
        return broken if local_fails else real(provider, **kwargs)

    def run():
        result = InferenceGateway().complete(
            "chat", MESSAGES, actor=user, workspace=workspace, stream=stream
        )
        return "".join(result) if stream else result.text

    with mock.patch("ai_core.gateway.get_adapter", side_effect=adapter_for):
        if local_fails:
            with pytest.raises(GatewayError):
                run()
        else:
            assert run()
    assert paid.method_calls == []
    assert budgets.spent(total, "monthly") == Decimal("10")


def test_a_named_budget_still_refuses_with_a_free_first_choice(total, user, workspace):
    """Only the catch-all budget makes the exception above."""
    ModelProvider.objects.create(
        name="fake-chat",
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake",
        priority=0,
    )
    cloud(priority=1)
    AIBudget.objects.create(name="narrow", purposes=["chat"], monthly_limit_usd=Decimal("1"))
    spend("1")
    with pytest.raises(BudgetExceeded) as caught:
        call("chat", actor=user, workspace=workspace)
    assert caught.value.budget == "narrow"


def test_a_metered_row_without_price_or_ceiling_serves_nothing(total, user, workspace):
    cloud(
        input_price_per_mtok=0,
        output_price_per_mtok=0,
        price_per_audio_second=0,
        price_per_mchar=0,
        price_per_image=0,
    )
    adapter = mock.Mock()
    adapter.complete.return_value = AdapterResult(text="ok", input_tokens=1, output_tokens=1)
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        with pytest.raises(NoProviderAvailable):
            call("chat", actor=user, workspace=workspace)
        assert adapter.method_calls == []
        total.is_active = False
        total.save()
        assert call("chat", actor=user, workspace=workspace).text == "ok"


# --- set_total_budget --------------------------------------------------------


def _entries():
    return [
        e.metadata
        for e in AuditLog.objects.filter(action="ai_core.total_budget_set").order_by("created_at")
    ]


def test_command_changes_the_limit_and_audits(capsys):
    call_command("set_total_budget", "12.50")
    call_command("set_total_budget", "12.5")
    assert AIBudget.objects.get(name="total_monthly").monthly_limit_usd == Decimal("12.5")
    first, second = _entries()
    assert (first["previous"]["monthly_limit_usd"], first["monthly_limit_usd"]) == ("10", "12.5")
    assert (first["changed"], first["created"]) == (["monthly_limit_usd"], False)
    assert second["changed"] == []
    assert "(unchanged)" in capsys.readouterr().out


def test_command_puts_a_switched_off_or_narrowed_row_back_in_force():
    AIBudget.objects.filter(name="total_monthly").update(is_active=False, purposes=["chat"])
    call_command("set_total_budget", "10")
    row = AIBudget.objects.get(name="total_monthly")
    assert (row.is_active, row.purposes) == (True, ["*"])
    assert _entries()[0]["previous"] == {
        "monthly_limit_usd": "10",
        "is_active": False,
        "purposes": ["chat"],
    }


def test_command_creates_a_missing_row():
    AIBudget.objects.filter(name="total_monthly").delete()
    call_command("set_total_budget", "5")
    row = AIBudget.objects.get(name="total_monthly")
    assert (row.purposes, row.monthly_limit_usd, row.is_active) == (["*"], Decimal("5"), True)
    assert _entries()[0]["created"] is True


@pytest.mark.parametrize("value", ["", "ten", "-1", "NaN", "Infinity", "10,5", "1.00001", "1e9"])
def test_command_refuses_anything_that_is_not_an_amount(value):
    with pytest.raises(CommandError):
        call_command("set_total_budget", "--", value)
    assert AIBudget.objects.get(name="total_monthly").monthly_limit_usd == Decimal("10")
    assert _entries() == []

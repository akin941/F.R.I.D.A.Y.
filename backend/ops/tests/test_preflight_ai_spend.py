"""Phase 19 branch 1b (ADR-023 D3/D4/D10): preflight `provider_pricing`,
`ai_budgets`, `ai_in_flight`, `ai_budget_overrun` and the owner-gated
`--cost-probe`. Read-only rows; the cost probe's gateway is a mock --
nothing is ever sent anywhere."""

import functools
import io
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.utils import timezone

from ai_core import metering
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_PRICING_KEY"


@pytest.fixture(autouse=True)
def env(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_PURPOSE_TIERS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder")
    monkeypatch.delenv("FRIDAY_OWNER_PROBE", raising=False)


def cloud(name, *, priority=10, **extra):
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "model_id": f"{name}-m",
        "base_url": "https://cloud.example.test/v1",
        "api_key_env_var": KEY_ENV,
        "locality": "cloud",
    }
    fields.update(extra)
    return ModelProvider.objects.create(name=name, priority=priority, **fields)


def rows_by_name(results):
    return {r.name: r for r in results}


# --- provider_pricing ---


def test_unpriced_row_serving_a_budgeted_purpose_fails_with_the_upgrade_hint():
    cloud("openai-primary")
    AIBudget.objects.create(name="chatcap", purposes=["chat"], monthly_limit_usd=Decimal("5"))
    result = rows_by_name(preflight._check_provider_pricing())["provider_pricing:openai-primary"]
    assert result.status == FAIL
    assert "no price and no ceiling" in result.detail
    assert "chat" in result.detail
    assert "seed_ai_defaults --fill-ceilings" in result.detail


def test_unknown_output_cap_is_reported_too():
    cloud("capless", ceiling_input_price_per_mtok=Decimal("1"))
    AIBudget.objects.create(name="chatcap", purposes=["chat"], monthly_limit_usd=Decimal("5"))
    result = rows_by_name(preflight._check_provider_pricing())["provider_pricing:capless"]
    assert result.status == FAIL
    assert "max_output_tokens" in result.detail
    # `--fill-ceilings` never touches a row with a price or ceiling, so the
    # hint points at the admin instead.
    assert "in the admin" in result.detail
    assert "--fill-ceilings" not in result.detail


def test_priced_row_with_null_output_cap_points_at_the_admin():
    cloud(
        "priced-capless",
        input_price_per_mtok=Decimal("1"),
        output_price_per_mtok=Decimal("2"),
    )
    AIBudget.objects.create(name="chatcap", purposes=["chat"], monthly_limit_usd=Decimal("5"))
    detail = rows_by_name(preflight._check_provider_pricing())[
        "provider_pricing:priced-capless"
    ].detail
    assert detail.startswith("unknown output cap (max_output_tokens is empty)")
    assert preflight.CAP_HINT in detail


def test_unpriced_row_reached_only_by_unbudgeted_purposes_warns():
    AIBudget.objects.update(is_active=False)  # the migrations' seeded budgets
    cloud("openai-primary")
    result = rows_by_name(preflight._check_provider_pricing())["provider_pricing:openai-primary"]
    assert result.status == WARN
    assert "only unbudgeted" in result.detail


def test_placeholder_prices_warn_verify_and_priced_rows_pass():
    cloud(
        "deepseek",
        input_price_per_mtok=Decimal("0.6"),
        output_price_per_mtok=Decimal("2.0"),
        max_output_tokens=4096,
    )
    result = rows_by_name(preflight._check_provider_pricing())["provider_pricing:deepseek"]
    assert (result.status, "verify" in result.detail) == (WARN, True)
    ModelProvider.objects.filter(name="deepseek").update(input_price_per_mtok=Decimal("0.5"))
    assert [(r.name, r.status) for r in preflight._check_provider_pricing()] == [
        ("provider_pricing", PASS)
    ]


def test_local_rows_are_not_metered():
    ModelProvider.objects.create(
        name="fake-local", provider_type=ModelProvider.ProviderType.FAKE, model_id="f"
    )
    assert [(r.name, r.status) for r in preflight._check_provider_pricing()] == [
        ("provider_pricing", PASS)
    ]


# --- ai_budgets ---


@pytest.mark.usefixtures("no_total_budget")
def test_metered_purposes_without_a_budget_warn():
    cloud("priced", input_price_per_mtok=Decimal("1"), max_output_tokens=100)
    result = preflight._check_ai_budgets()
    assert result.status == WARN
    assert "chat" in result.detail
    AIBudget.objects.create(
        name="everything", purposes=sorted(metering.known_purposes()), monthly_limit_usd=1
    )
    assert preflight._check_ai_budgets().status == PASS


# --- ai_in_flight ---


def _row(*, minutes_ago=0, day=None, **fields):
    row = ModelUsage.objects.create(**fields)
    at = timezone.now() - timedelta(minutes=minutes_ago)
    if day is not None:
        at = timezone.make_aware(timezone.datetime.combine(day, timezone.datetime.min.time()))
        at += timedelta(hours=12)
    ModelUsage.objects.filter(pk=row.pk).update(created_at=at)
    return row


def test_a_stale_in_flight_row_fails(settings):
    settings.AI_IN_FLIGHT_ALERT_MINUTES = 60
    _row(minutes_ago=30, purpose="chat", error_type="in_flight")
    assert preflight._check_ai_in_flight().status == PASS
    _row(minutes_ago=61, purpose="chat", error_type="in_flight")
    result = preflight._check_ai_in_flight()
    assert (result.status, result.detail.startswith("1 reservation")) == (FAIL, True)


# --- ai_budget_overrun ---


def test_overrun_warns_until_the_since_date_is_set(settings):
    settings.AI_BUDGET_OVERRUN_SINCE = ""
    result = preflight._check_ai_budget_overrun()
    assert result.status == WARN
    assert "docs/runbooks/providers-media.md" in result.detail
    settings.AI_BUDGET_OVERRUN_SINCE = "not-a-date"
    assert preflight._check_ai_budget_overrun().status == FAIL


def test_overrun_warns_while_the_since_date_is_in_the_future(settings):
    """A date the owner set ahead (e.g. the first of next month) counts
    nothing yet: a WARN naming it, never a PASS for an unstarted month."""
    tomorrow = timezone.localdate() + timedelta(days=1)
    settings.AI_BUDGET_OVERRUN_SINCE = tomorrow.isoformat()
    result = preflight._check_ai_budget_overrun()
    assert result.status == WARN
    assert result.detail == (
        f"AI_BUDGET_OVERRUN_SINCE is {tomorrow.isoformat()}: counting has not started"
    )
    settings.AI_BUDGET_OVERRUN_SINCE = timezone.localdate().isoformat()
    assert preflight._check_ai_budget_overrun().status == PASS


def _overrun_setup(settings):
    today = timezone.localdate()
    settings.AI_BUDGET_OVERRUN_SINCE = (today - timedelta(days=1)).isoformat()
    AIBudget.objects.create(name="cap", purposes=["chat"], daily_limit_usd=Decimal("1"))
    return today


def test_a_reservation_overrun_fails(settings):
    today = _overrun_setup(settings)
    for _ in range(2):
        _row(
            day=today,
            purpose="chat",
            estimated_cost=Decimal("0.6"),
            context_report={"reserved_estimate_usd": "0.6"},
        )
    result = preflight._check_ai_budget_overrun()
    assert result.status == FAIL
    assert "(reservation)" in result.detail


def test_a_correction_overrun_warns_with_its_amount(settings):
    today = _overrun_setup(settings)
    _row(
        day=today,
        purpose="chat",
        estimated_cost=Decimal("0.6"),
        context_report={"reserved_estimate_usd": "0.5"},
    )
    _row(
        day=today,
        purpose="chat",
        estimated_cost=Decimal("0.7"),
        context_report={"reserved_estimate_usd": "0.4", "estimated_cost_before_correction": "0.4"},
    )
    result = preflight._check_ai_budget_overrun()
    assert result.status == WARN
    assert "(correction, +0.3" in result.detail


def test_a_lost_row_counts_at_its_estimate_and_is_never_a_correction(settings):
    today = _overrun_setup(settings)
    _row(
        day=today,
        purpose="chat",
        estimated_cost=Decimal("0.6"),
        error_type="lost",
        context_report={"reserved_estimate_usd": "0.3"},  # inconsistent on purpose
    )
    _row(
        day=today,
        purpose="chat",
        estimated_cost=Decimal("0.5"),
        context_report={"reserved_estimate_usd": "0.5"},
    )
    result = preflight._check_ai_budget_overrun()
    assert result.status == FAIL  # 0.6 (lost, at its written estimate) + 0.5 > 1
    assert "correction" not in result.detail


def test_windows_before_the_since_date_are_not_graded(settings):
    today = timezone.localdate()
    settings.AI_BUDGET_OVERRUN_SINCE = today.isoformat()
    AIBudget.objects.create(name="cap", purposes=["chat"], daily_limit_usd=Decimal("1"))
    _row(day=today - timedelta(days=1), purpose="chat", estimated_cost=Decimal("5"))
    assert preflight._check_ai_budget_overrun().status == PASS


def test_grading_is_per_month_and_per_day():
    budget = SimpleNamespace(
        name="cap", purposes=["chat"], daily_limit_usd=Decimal("1"), monthly_limit_usd=Decimal("2")
    )
    today = date(2026, 12, 6)
    rows = [
        {
            "day": date(2026, 11, d),
            "purpose": "chat",
            "cost": Decimal("0.9"),
            "reserved": Decimal("0.9"),
            "before": None,
            "error_type": "",
        }
        for d in (1, 2, 3)
    ]
    fails, warns = preflight.grade_budget_overrun(
        rows, [budget], since=date(2026, 11, 1), today=today
    )
    assert fails == ["cap monthly 2026-11: 2.7 > 2 (reservation)"]
    assert warns == []


def test_the_total_budget_grades_every_purpose_but_the_external_runs():
    budget = SimpleNamespace(
        name="total_monthly", purposes=["*"], daily_limit_usd=None, monthly_limit_usd=Decimal("2")
    )
    today = date(2026, 12, 6)

    def grade(*purposes):
        rows = [
            {
                "day": today,
                "purpose": purpose,
                "cost": Decimal("1.5"),
                "reserved": Decimal("1.5"),
                "before": None,
                "error_type": "",
            }
            for purpose in purposes
        ]
        return preflight.grade_budget_overrun(rows, [budget], since=date(2026, 12, 1), today=today)

    assert grade("chat", "harness.briefing") == (
        ["total_monthly monthly 2026-12: 3.0 > 2 (reservation)"],
        [],
    )
    assert grade("chat", "harness.discovery", "harness.implementation", "harness.review") == (
        [],
        [],
    )


def test_ai_budgets_passes_with_the_total_and_warns_without_it():
    cloud("openai-primary", input_price_per_mtok=Decimal("1"))
    assert preflight._check_ai_budgets().status == PASS
    AIBudget.objects.filter(name="total_monthly").update(is_active=False)
    result = preflight._check_ai_budgets()
    assert result.status == WARN
    assert "chat" in result.detail


GUARDS = {
    "voice_budget": (preflight._check_voice_budget, FAIL),
    "voice_eval_budget": (preflight._check_voice_eval_budget, WARN),
    "learning_budget": (preflight._check_learning_budget, FAIL),
    "trust_check": (preflight._check_trust_check, FAIL),
    "proactive_digest": (preflight._check_proactive_digest, FAIL),
    "skills_ai": (preflight._check_skills_ai, FAIL),
    "intents_ai": (preflight._check_intents_ai, FAIL),
    "flows_ai": (preflight._check_flows_ai, FAIL),
}


@pytest.mark.parametrize("how", ["deleted", "inactive"])
@pytest.mark.parametrize("name", sorted(GUARDS))
def test_the_total_never_stands_in_for_a_purposes_own_budget(name, how):
    """`total_monthly` stays active; every narrower budget is gone."""
    check, status = GUARDS[name]
    narrow = AIBudget.objects.exclude(name="total_monthly")
    if how == "deleted":
        narrow.delete()
    else:
        narrow.update(is_active=False)
    assert AIBudget.objects.get(is_active=True).name == "total_monthly"
    result = check()
    assert result.status == status
    assert "no active budget covers" in result.detail


@pytest.mark.parametrize("name", ["voice_budget", "learning_budget"])
def test_the_total_never_hides_a_missing_monthly_cap(name):
    call_command("seed_ai_defaults", stdout=StringIO())
    check, _ = GUARDS[name]
    assert check().status == PASS
    AIBudget.objects.exclude(name="total_monthly").update(monthly_limit_usd=None)
    result = check()
    assert result.status == WARN
    assert "no monthly cap on" in result.detail


def test_the_image_row_must_name_its_own_purpose():
    AIBudget.objects.filter(name="image").update(purposes=["chat"])
    assert preflight._check_image_budget().status == FAIL


# --- personal data on OpenRouter rows (Phase 23 D2) ---


def test_an_openrouter_audio_row_is_reported_unusable_whatever_its_flag():
    row = cloud(
        "or-tts",
        capability=ModelProvider.Capability.TTS,
        base_url="https://openrouter.ai/api/v1",
        personal_data_allowed=True,
        upstream_providers=["amazon-bedrock"],
    )
    reason = "OpenRouter requests of this kind cannot carry the no-retention setting"
    assert preflight._speech_row_skip(row) == reason
    assert preflight._provider_call_skip(row) == reason
    row.personal_data_allowed = False
    assert preflight._speech_row_skip(row) == "not personal_data_allowed"
    row.base_url, row.personal_data_allowed = "https://cloud.example.test/v1", True
    assert preflight._speech_row_skip(row) == ""


# --- the owner-gated cost probe ---


class FakeStdin(io.StringIO):
    def __init__(self, text, *, tty):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.fixture
def probe(monkeypatch):
    cloud("openrouter", priority=40)
    calls = []

    class Gateway:
        def complete(self, purpose, messages, *, only_provider, **kwargs):
            calls.append(only_provider)
            return SimpleNamespace(
                usage=SimpleNamespace(context_report={"cost_source": "provider"})
            )

    monkeypatch.setattr(preflight, "gateway_factory", Gateway)
    monkeypatch.setattr(
        preflight, "run_preflight", functools.partial(preflight.run_preflight, checks=())
    )
    return calls


def _run(*args):
    out = StringIO()
    call_command("preflight", *args, stdout=out)
    return out.getvalue().splitlines()


def test_cost_probe_without_the_owner_opt_in_calls_nothing(probe, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    assert "WARN  cost_probe  owner step: cloud call skipped" in _run("--cost-probe")
    assert probe == []


def test_cost_probe_with_the_owner_opt_in_reports_the_cost_field(probe, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    lines = _run("--cost-probe")
    assert any("cost probe: one more tiny call to openrouter" in line for line in lines)
    assert "PASS  cost_probe  response carried a cost field (usage.cost)" in lines
    assert probe == ["openrouter"]


def test_cost_probe_with_no_model_calls_is_skipped(probe, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    assert "WARN  cost_probe  skipped (--no-model-calls)" in _run(
        "--cost-probe", "--no-model-calls"
    )
    assert probe == []

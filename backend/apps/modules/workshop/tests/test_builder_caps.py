"""Phase 7 branch 2a, brief D5 cap tests (a)-(d) and the D6 refusals: every
pack refusal happens before the gateway (zero ModelUsage rows); the
gateway's own `BudgetExceeded` maps per window with exactly one
`budget_exceeded` row and no adapter request; provider outcomes map to
their codes; the in-flight constraint is `workshop_busy`."""

from decimal import Decimal
from unittest import mock

import pytest
from django.db import IntegrityError

from ai_core.adapters.base import AdapterError
from ai_core.models import AIBudget, ModelUsage
from apps.modules.workshop import builder, services
from apps.modules.workshop.models import WorkshopBuild, WorkshopCall, WorkshopVersion
from apps.modules.workshop.tests.builder_helpers import (
    adapter,
    adapters,
    budget,
    built,
    cloud,
    gateway_env_fixture,  # noqa: F401 -- the `gateway_env` fixture
    ok,
    patch_text,
    request,
    spec_text,
)
from apps.modules.workshop.tests.conftest import in_flight_call

pytestmark = pytest.mark.django_db


@pytest.fixture
def cheap(gateway_env):
    """The default strong/mid row's shape: 3 / 15 USD per million tokens."""
    return cloud("cheap", priority=10)


def _run(call, mapping):
    with adapters(mapping):
        return builder.run_call(call.pk)


# --- D5 (a)-(d) -------------------------------------------------------------------


def test_a_first_build_and_a_change_after_forty_cents_fit_the_default_caps(owner, workspace, cheap):
    call = request(owner, workspace)
    done = _run(call, {"cheap": adapter(ok(spec_text(), cost="0.40"))})
    assert done.status == "succeeded"
    build = WorkshopBuild.objects.get(pk=done.build_id)
    assert builder.receipt_total(build) == Decimal("0.40")
    change = request(owner, workspace, text="büyüt", mode="change", build=build)
    assert _run(change, {"cheap": adapter(ok(patch_text()))}).status == "succeeded"
    reserved = ModelUsage.objects.get(purpose="workshop.build").context_report
    assert Decimal(reserved["reserved_estimate_usd"]) > Decimal("0.36")


def test_a_placeholder_row_tried_first_is_skipped_never_refused(owner, workspace, gateway_env):
    # The 15 / 75 USD placeholder row has the better priority: the gateway
    # tries it first, its reservation (> 1.50) does not fit the session
    # window, it is skipped and the 3 / 15 row serves the build.
    cloud("openrouter", priority=1, ceiling=("15", "75"))
    cloud("cheap", priority=10)
    placeholder, served = adapter(), adapter(ok(spec_text()))
    call = request(owner, workspace)
    done = _run(call, {"openrouter": placeholder, "cheap": served})
    assert (done.status, done.error_code) == ("succeeded", "")
    placeholder.complete.assert_not_called()
    final = ModelUsage.objects.get(is_final=True)
    assert final.provider.name == "cheap"
    assert {"provider": "openrouter", "skipped": "budget:workshop"} in final.context_report[
        "attempts"
    ]


def test_a_cap_below_one_reservation_is_the_gateways_call_over_cap(
    owner, workspace, cheap, settings
):
    settings.WORKSHOP_BUILD_CAP_USD = 0.30
    AIBudget.objects.filter(name="workshop").update(session_limit_usd=Decimal("0.30"))
    fake = adapter(ok(spec_text()))
    done = _run(request(owner, workspace), {"cheap": fake})
    assert (done.status, done.error_code) == ("refused", "workshop_call_over_cap")
    [row] = ModelUsage.objects.all()
    assert row.error_type == "budget_exceeded" and row.is_final
    fake.complete.assert_not_called()
    assert not WorkshopVersion.objects.exists()


def test_a_spent_receipt_is_the_services_build_cap(owner, workspace, cheap):
    build = built(owner, workspace)
    ModelUsage.objects.create(
        workspace=workspace,
        purpose="workshop.change",
        estimated_cost=Decimal("1.50"),
        context_report={"workshop": {"build": str(build.pk), "call": "lost", "op": "change"}},
    )
    before = ModelUsage.objects.count()
    with pytest.raises(builder.WorkshopBuildCap):
        request(owner, workspace, text="büyüt", mode="change", build=build)
    assert ModelUsage.objects.count() == before
    assert not WorkshopCall.objects.filter(status="pending").exists()


# --- the gateway's BudgetExceeded, per window --------------------------------------


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        ({"session_limit_usd": Decimal("0.10")}, "workshop_call_over_cap"),
        ({"session_limit_usd": None, "daily_limit_usd": Decimal("0.10")}, "workshop_daily_cap"),
        (
            {
                "session_limit_usd": None,
                "daily_limit_usd": None,
                "monthly_limit_usd": Decimal("0.1"),
            },
            "workshop_budget_exceeded",
        ),
    ],
)
def test_the_workshop_budget_windows_map_to_codes(owner, workspace, cheap, limits, code):
    AIBudget.objects.filter(name="workshop").update(**limits)
    fake = adapter(ok(spec_text()))
    done = _run(request(owner, workspace), {"cheap": fake})
    assert (done.status, done.error_code) == ("refused", code)
    assert ModelUsage.objects.filter(error_type="budget_exceeded").count() == 1
    assert ModelUsage.objects.count() == 1
    fake.complete.assert_not_called()


def test_another_budget_is_workshop_budget_exceeded(owner, workspace, cheap):
    AIBudget.objects.filter(name="workshop").update(is_active=False)
    AIBudget.objects.create(
        name="other", purposes=["workshop.build"], monthly_limit_usd=Decimal("0.01")
    )
    done = _run(request(owner, workspace), {"cheap": adapter(ok(spec_text()))})
    assert (done.status, done.error_code) == ("refused", "workshop_budget_exceeded")
    assert ModelUsage.objects.get().error_type == "budget_exceeded"


def test_provider_outcomes(owner, workspace, gateway_env):
    done = _run(request(owner, workspace), {})
    assert (done.status, done.error_code) == ("failed", "workshop_provider_unavailable")
    cloud("cheap", priority=10)
    fatal = AdapterError("auth_error", retryable=False)
    done = _run(request(owner, workspace), {"cheap": adapter(fatal)})
    assert (done.status, done.error_code) == ("failed", "workshop_provider_error")


# --- D6 refusals before the gateway -------------------------------------------------


def test_the_instruction_rules(owner, workspace, cheap, settings):
    with pytest.raises(services.WorkshopError) as empty:
        request(owner, workspace, text=" \x00\x07 ")
    assert empty.value.code == "invalid"
    with pytest.raises(builder.WorkshopPromptTooLong):
        request(owner, workspace, text="x" * (settings.WORKSHOP_MAX_PROMPT_CHARS + 1))
    # Invisible format characters go too: a zero-width space, a bidi
    # override and isolate, a soft hyphen, a word joiner and tag characters
    # (U+E0000-E007F); visible marks and line breaks stay.
    call = request(
        owner,
        workspace,
        text="  a\x00b\nc​‮d⁦­e⁠\U000e0041\U000e007f́ ",
    )
    assert call.instruction == "ab\ncdé"
    with pytest.raises(services.WorkshopError) as invisible:
        request(owner, workspace, text="​‍﻿\U000e0001")
    assert invisible.value.code == "invalid"
    assert not ModelUsage.objects.exists()


def test_one_call_in_flight(owner, workspace, cheap):
    build = built(owner, workspace)
    in_flight_call(build, owner)
    with pytest.raises(services.WorkshopBusy):
        request(owner, workspace, text="x", mode="change", build=build)
    # The race the service check cannot see: the constraint maps to busy.
    WorkshopCall.objects.filter(status="pending").delete()
    real = services.in_flight_calls

    def blind(workspace):
        return real(workspace).none()

    with mock.patch.object(services, "in_flight_calls", side_effect=blind):
        in_flight_call(build, owner)
        with pytest.raises(services.WorkshopBusy):
            request(owner, workspace, text="x", mode="change", build=build)
    assert not ModelUsage.objects.filter(purpose="workshop.change").exists()


def test_an_unrelated_integrity_error_is_not_busy(owner, workspace, cheap):
    with mock.patch.object(WorkshopCall.objects, "create", side_effect=IntegrityError("other")):
        with pytest.raises(IntegrityError):
            request(owner, workspace)


def test_the_version_limit(owner, workspace, cheap, settings):
    build = built(owner, workspace)
    settings.WORKSHOP_MAX_VERSIONS_PER_BUILD = 1
    with pytest.raises(services.WorkshopVersionLimit):
        request(owner, workspace, text="x", mode="change", build=build)


@pytest.mark.parametrize("which", ["spend", "count", "budget"])
def test_the_daily_caps(owner, workspace, cheap, settings, which):
    if which == "spend":
        ModelUsage.objects.create(
            workspace=workspace, purpose="workshop.build", estimated_cost=Decimal("3")
        )
    elif which == "count":
        settings.WORKSHOP_CALLS_PER_DAY = 1
        built(owner, workspace)
    else:
        # The effective daily bound is the lower of the two: the budget's
        # installation-wide window at 0.5 is reached before the pack's 3.00.
        AIBudget.objects.filter(name="workshop").update(daily_limit_usd=Decimal("0.5"))
        ModelUsage.objects.create(
            workspace=workspace, purpose="workshop.build", estimated_cost=Decimal("0.5")
        )
        assert builder.effective_daily_cap() == Decimal("0.5")
    before = ModelUsage.objects.count()
    with pytest.raises(builder.WorkshopDailyCap):
        request(owner, workspace)
    assert ModelUsage.objects.count() == before


def test_refusals_are_audited_without_text(owner, workspace, cheap):
    from audit.models import AuditLog

    with pytest.raises(builder.WorkshopPromptTooLong):
        request(owner, workspace, text="gizli " * 1000)
    row = AuditLog.objects.get(action="workshop.call_refused")
    assert row.metadata["code"] == "workshop_prompt_too_long"
    assert "gizli" not in str(row.metadata)


def test_the_budget_row_default_session_is_the_build_cap():
    assert budget().session_limit_usd == Decimal("1.5")

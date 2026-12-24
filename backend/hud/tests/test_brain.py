"""`GET /api/v1/hud/brain` (Phase 23 D9): role x endpoint, the month's numbers
and the brain's state. Rows only; no provider is asked."""

from decimal import Decimal

import pytest

from ai_core import brain
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from hud.tests.test_events import PRINCIPALS

pytestmark = pytest.mark.django_db

BRAIN = "/api/v1/hud/brain"


@pytest.fixture(autouse=True)
def total(settings):
    settings.AI_FAKE_PROVIDER = False
    budget, _ = AIBudget.objects.update_or_create(
        name="total_monthly",
        defaults={"purposes": ["*"], "monthly_limit_usd": Decimal("10"), "is_active": True},
    )
    return budget


@pytest.mark.parametrize(("principal", "expected"), PRINCIPALS)
def test_role_matrix(principal_client, principal, expected):
    response = principal_client(principal).get(BRAIN)
    assert response.status_code == expected
    if expected != 200:
        assert "month" not in response.json()
    if expected == 403 and principal.startswith("owner-pat"):
        assert response.json()["code"] in {"channel_forbidden", "token_kind_forbidden"}


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_read_only(web_client, owner, method):
    assert getattr(web_client(owner), method)(BRAIN).status_code == 405


def test_the_month_and_the_limit(web_client, owner, workspace):
    ModelUsage.objects.create(purpose="chat", workspace=workspace, estimated_cost=Decimal("1.2351"))
    ModelUsage.objects.create(purpose="memory.retrieval", estimated_cost=Decimal("0.004"))
    response = web_client(owner).get(BRAIN)
    assert response["Cache-Control"] == "private, no-store"
    body = response.json()
    assert body["brain"] == "none"
    resets_on = body["month"].pop("resets_on")
    assert resets_on == brain.month().resets_on.isoformat()
    assert body["month"] == {
        "spent_usd": "1.23",
        "limit_usd": "10.00",
        "percent": 12,
        "warning": False,
        "exhausted": False,
    }


@pytest.mark.parametrize(
    ("spent", "warning", "exhausted"),
    [("7.99", False, False), ("8", True, False), ("10", True, True)],
)
def test_the_warning_and_the_end(web_client, owner, spent, warning, exhausted):
    ModelUsage.objects.create(purpose="chat", estimated_cost=Decimal(spent))
    month = web_client(owner).get(BRAIN).json()["month"]
    assert (month["warning"], month["exhausted"]) == (warning, exhausted)


@pytest.mark.parametrize(
    ("spent", "shown", "exhausted"),
    [("9.999999", "9.99", False), ("10", "10.00", True), ("10.009", "10.00", True)],
)
def test_the_full_amount_is_shown_only_at_the_limit(web_client, owner, spent, shown, exhausted):
    ModelUsage.objects.create(purpose="chat", estimated_cost=Decimal(spent))
    month = web_client(owner).get(BRAIN).json()["month"]
    assert (month["spent_usd"], month["exhausted"]) == (shown, exhausted)


def test_without_an_active_limit_there_is_no_month(web_client, owner, total):
    total.is_active = False
    total.save()
    assert web_client(owner).get(BRAIN).json()["month"] is None


def test_a_connected_brain(web_client, owner, monkeypatch):
    monkeypatch.setenv(brain.KEY_ENV, "placeholder")
    ModelProvider.objects.create(
        name=brain.DAILY.name, personal_data_allowed=True, **brain.DAILY.fields()
    )
    response = web_client(owner).get(BRAIN)
    assert response.json()["brain"] == "connected"
    assert "placeholder" not in response.content.decode()


def test_throttled(web_client, owner, monkeypatch):
    from rest_framework.throttling import ScopedRateThrottle

    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"hud_brain": "1/min"})
    client = web_client(owner)
    assert client.get(BRAIN).status_code == 200
    assert client.get(BRAIN).status_code == 429

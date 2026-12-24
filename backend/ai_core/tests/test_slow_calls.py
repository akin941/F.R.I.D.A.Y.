"""Phase 22 D5/D6 in the gateway: `read_timeout` and `retry_timeouts`,
`provider_gap`, the `attachments` budget and the fake answers."""

from decimal import Decimal
from unittest import mock

import pytest
from django.core.management import call_command

from ai_core import routing
from ai_core.adapters.base import AdapterError, AdapterResult
from ai_core.adapters.fake import FAKE_DOCUMENT_RESPONSE, FAKE_VISION_RESPONSE, FakeAdapter
from ai_core.exceptions import GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider
from ai_core.tests.test_vision import ai_settings, row  # noqa: F401 -- fixture

pytestmark = pytest.mark.django_db

MESSAGES = [{"role": "user", "content": "x"}]


@pytest.fixture
def failing(monkeypatch, settings):
    """Every row fails with the error type in `failing.error`."""
    settings.AI_MAX_RETRIES = 2
    settings.AI_PROVIDER_FAILURE_THRESHOLD = 1
    seen = mock.Mock(error="timeout", calls=[])

    def adapter_for(provider, *, read_timeout, **_):
        def fail(*args, **kwargs):
            seen.calls.append((provider.name, read_timeout))
            raise AdapterError(seen.error, retryable=True)

        def stream(*args, **kwargs):
            fail()
            yield

        return mock.Mock(complete=fail, stream=stream)

    monkeypatch.setattr("ai_core.gateway.get_adapter", adapter_for)
    return seen


def _call(stream, **kwargs):
    with pytest.raises(GatewayError) as caught:
        answer = InferenceGateway().complete("test", MESSAGES, stream=stream, **kwargs)
        list(answer)
    return caught.value.error_type


@pytest.mark.parametrize("stream", [False, True])
def test_a_slow_call_does_not_repeat_or_count_a_timeout(failing, stream):
    rows = [row("a", priority=0, local=True), row("b", priority=1, local=True)]
    assert _call(stream, read_timeout=180, retry_timeouts=False) == "timeout"
    assert failing.calls == [("a", 180), ("b", 180)]
    # A heavy picture must not take the row away from ordinary chat.
    assert routing.cooling_ids(r.pk for r in rows) == set()


def test_other_errors_and_other_calls_keep_todays_rules(failing):
    local = row("a", priority=0, local=True)
    assert _call(False) == "timeout"
    assert failing.calls == [("a", 60)] * 3
    assert routing.cooling_ids([local.pk]) == {local.pk}

    failing.calls.clear()
    failing.error = "provider_error"
    other = row("b", priority=0, local=True)
    ModelProvider.objects.filter(pk=local.pk).update(is_active=False)
    assert _call(False, retry_timeouts=False) == "provider_error"
    assert len(failing.calls) == 3
    assert routing.cooling_ids([other.pk]) == {other.pk}


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({"vision": True, "local_only": True, "personal_data": True}, "vision_required"),
        ({"local_only": True, "personal_data": True}, "local_only_required"),
        ({"personal_data": True}, "personal_data_required"),
        ({}, None),
    ],
)
def test_provider_gap_says_what_the_call_would(arguments, reason, monkeypatch):
    row("cloud", priority=0)
    gateway = InferenceGateway()
    assert gateway.provider_gap(purpose="test", **arguments) == reason
    assert gateway.has_eligible_provider(purpose="test", **arguments) is (reason is None)
    if reason in ("local_only_required", "personal_data_required"):
        with pytest.raises(NoProviderAvailable) as caught:
            gateway.complete("test", MESSAGES, **arguments)
        assert caught.value.routing_reason == reason


def test_provider_gap_without_any_row():
    assert InferenceGateway().provider_gap(purpose="test") == ""


def test_provider_gap_counts_the_callers_output_cap():
    """A budgeted call needs a known output cap; the caller's counts."""
    AIBudget.objects.create(name="t", purposes=["test"], daily_limit_usd=1)
    row("cloud", priority=0, max_output_tokens=None)
    gateway = InferenceGateway()
    assert gateway.provider_gap(purpose="test") == ""
    assert gateway.provider_gap(purpose="test", params={"max_tokens": 2048}) is None


def test_attachments_budget_migration_matches_the_seed():
    def limits():
        budget = AIBudget.objects.get(name="attachments")
        return budget.purposes, budget.monthly_limit_usd, budget.daily_limit_usd

    expected = (["chat.vision", "chat.document"], Decimal("10"), Decimal("2"))
    assert limits() == expected
    AIBudget.objects.filter(name="attachments").delete()
    call_command("seed_ai_defaults", stdout=mock.Mock())
    assert limits() == expected
    # An owner's edit survives a reseed.
    AIBudget.objects.filter(name="attachments").update(daily_limit_usd=Decimal("7"))
    call_command("seed_ai_defaults", stdout=mock.Mock())
    assert limits()[2] == Decimal("7")


def test_the_fake_answers_never_repeat_the_input():
    adapter = FakeAdapter(ModelProvider(name="f", provider_type="fake", model_id="x"))
    messages = [{"role": "user", "content": "SECRET"}]
    answers = {
        purpose: adapter.complete(messages, {}, purpose=purpose)
        for purpose in ("chat.vision", "chat.document")
    }
    assert all(isinstance(answer, AdapterResult) for answer in answers.values())
    assert answers["chat.vision"].text == FAKE_VISION_RESPONSE
    assert answers["chat.document"].text == FAKE_DOCUMENT_RESPONSE

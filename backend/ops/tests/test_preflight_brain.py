"""Phase 23 D7: preflight row `brain`, from stored rows only."""

import io

import httpx
import pytest
from django.core.management import call_command

from ai_core import brain
from ai_core.models import AIBudget, ModelProvider
from audit.services import record_audit
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def connected(settings, monkeypatch):
    """A connected brain; every test breaks one thing. Any HTTP call fails."""

    def refuse(*args, **kwargs):
        raise AssertionError("no network")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    settings.AI_FAKE_PROVIDER = False
    monkeypatch.setenv(brain.KEY_ENV, "placeholder-value")
    for row in brain.ROWS:
        ModelProvider.objects.create(name=row.name, personal_data_allowed=True, **row.fields())
    call_command("set_total_budget", "10", stdout=io.StringIO())
    checked(dict.fromkeys(brain.NAMES, ""))


def checked(gaps):
    record_audit(action="ai_core.brain_checked", metadata={"gaps": gaps})


def result():
    (row,) = preflight.check_brain()
    assert row.name == "brain"
    assert "placeholder-value" not in row.detail
    return row.status, row.detail


def test_registered():
    assert dict(preflight.CHECKS)["brain"] is preflight.check_brain


def test_connected():
    status, detail = result()
    assert status == PASS and "no-retention list read on 20" in detail


def test_not_connected_names_the_command():
    ModelProvider.objects.all().delete()
    assert result() == (WARN, "not connected (`make friday-brain`)")


def test_not_connected_says_when_only_this_mac_may_answer(monkeypatch):
    monkeypatch.setenv("OLLAMA_API_KEY", "placeholder-value")
    ModelProvider.objects.all().delete()
    ModelProvider.objects.create(
        name="ollama",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        base_url="http://host.docker.internal:11434/v1",
        api_key_env_var="OLLAMA_API_KEY",
        model_id="deleted-model",
        locality=ModelProvider.Locality.LOCAL,
    )
    status, detail = result()
    assert status == WARN
    assert detail == ("not connected; only a model on this Mac may answer (`make friday-brain`)")


@pytest.mark.parametrize("field", ["is_active", "personal_data_allowed"])
def test_a_row_that_is_off_is_named(field):
    ModelProvider.objects.filter(name="brain-strong").update(**{field: False})
    assert result() == (WARN, "not connected: brain-strong")


def test_the_key_and_the_limit_must_be_there(monkeypatch):
    AIBudget.objects.filter(name="total_monthly").update(is_active=False)
    status, detail = result()
    assert status == FAIL and "limit" in detail
    monkeypatch.delenv(brain.KEY_ENV)
    status, detail = result()
    assert status == FAIL and brain.KEY_ENV in detail


def test_the_fake_provider_is_a_warning(settings):
    settings.AI_FAKE_PROVIDER = True
    status, detail = result()
    assert status == WARN and "AI_FAKE_PROVIDER" in detail


def test_the_last_look_at_the_list_counts():
    checked({**dict.fromkeys(brain.NAMES, ""), "brain-daily": "not_listed"})
    record_audit(action="ai_core.brain_checked", metadata={"failed": "unreachable"})
    assert result() == (WARN, "not on the no-retention list: brain-daily")

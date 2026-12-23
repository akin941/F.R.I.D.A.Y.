"""Phase 18 D6/D8: `check_intents` -- `intents_beat` (the hourly expiry on
the worker beat), `intents_ai` (the `intents.draft` tier, budget and
prompt) and `intents` (active intents with the heartbeat off or paused are
a WARN owner step). Read-only: no model call, nothing stored, no label in a
detail."""

from importlib import import_module

import pytest
from django.apps import apps as django_apps

from ai_core.models import AIBudget, ModelUsage, PromptTemplate
from core.channels import CHANNEL_WEB
from intents import services as intent_services
from ops import preflight
from ops.preflight import FAIL, PASS, WARN
from proactive.models import ProactivePause, ProactiveSchedule
from skills.tests.helpers import make_owner, personal_of

pytestmark = pytest.mark.django_db

MIGRATION = import_module("ai_core.migrations.0019_intents_draft_prompt_and_budget")


@pytest.fixture(autouse=True)
def seeded(db):
    MIGRATION.create_prompt_and_budget(django_apps, None)


@pytest.fixture
def owner(db):
    return make_owner()


@pytest.fixture
def workspace(owner):
    return personal_of(owner)


def _rows():
    return {row.name: row for row in preflight.check_intents()}


def _intent(workspace, owner, label="Gizli etiket"):
    return intent_services.create_intent(
        workspace=workspace,
        actor=owner,
        channel=CHANNEL_WEB,
        event_kind="tasks.completed",
        label=label,
    )


def _heartbeat(workspace, owner):
    schedule = ProactiveSchedule(
        workspace=workspace,
        kind=ProactiveSchedule.Kind.HEARTBEAT,
        enabled=True,
        created_by=owner,
        interval_minutes=15,
    )
    schedule.save()
    return schedule


def test_registered_in_the_preflight():
    assert ("intents", preflight.check_intents) in preflight.CHECKS


def test_all_pass_with_no_intent():
    rows = _rows()
    assert {name: row.status for name, row in rows.items()} == {
        "intents_beat": PASS,
        "intents_ai": PASS,
        "intents": PASS,
    }
    assert not ModelUsage.objects.exists()


def test_the_beat_row_fails_without_the_expiry(monkeypatch):
    schedules, registered = preflight.beat_schedules()
    worker = {k: v for k, v in schedules["worker"].items() if v["task"] != "intents.tasks.expire"}
    monkeypatch.setattr(
        preflight, "beat_schedules", lambda: ({**schedules, "worker": worker}, registered)
    )
    row = _rows()["intents_beat"]
    assert row.status == FAIL and "intents.tasks.expire not on the worker beat" in row.detail


@pytest.mark.usefixtures("no_total_budget")
def test_the_ai_row_fails_without_the_prompt_or_the_budget():
    PromptTemplate.objects.filter(name="friday_intents_draft").delete()
    assert _rows()["intents_ai"].status == FAIL
    MIGRATION.create_prompt_and_budget(django_apps, None)
    AIBudget.objects.filter(name="intents").delete()
    assert _rows()["intents_ai"].status == FAIL


def test_active_intents_without_the_heartbeat_are_an_owner_step(owner, workspace):
    _intent(workspace, owner)
    row = _rows()["intents"]
    assert row.status == WARN and "owner step" in row.detail
    assert "Gizli" not in row.detail and "personal: 1 active" in row.detail
    schedule = _heartbeat(workspace, owner)
    assert _rows()["intents"].status == PASS
    ProactivePause(workspace=workspace, paused_by=owner).save()
    assert _rows()["intents"].status == WARN
    ProactivePause.objects.all().delete()
    ProactiveSchedule.objects.filter(pk=schedule.pk).update(enabled=False)
    assert _rows()["intents"].status == WARN

"""Shared fixtures for the Phase 18 D3 experience tests: sources recorded
through the port, the `skills.propose` prompt (seeded by the ai_core 0017
migration function), a fake provider and a helper that sets the fake
reviewer's answer."""

import json
import uuid
from importlib import import_module

import pytest
from django.apps import apps as django_apps

from ai_core.adapters import fake
from ai_core.models import ModelProvider
from skills import ports
from skills.models import ExperienceSource
from skills.tests.helpers import make_owner, personal_of

MIGRATION = import_module("ai_core.migrations.0017_skills_propose_prompt_and_budget")

OWNER_TEXTS = (
    "Haftalık raporu hazırla: önce takvimi oku, sonra açık görevleri listele.",
    "Bu hafta için rapor çıkar; takvimdeki toplantıları ve görevleri topla.",
    "Rapor zamanı: takvim ve görev listesinden bir özet yaz lütfen.",
)
STEPS = [
    {"turn": 0, "intent": "connector_read", "tool": "calendar_events"},
    {"turn": 0, "intent": "connector_read", "tool": "calendar_events", "source": "google"},
    {"turn": 1, "intent": "tool_request", "tool": "task_list"},
]


def record(workspace, *, text=None, skills_used=(), steps=None, personal_data=False, ref=None):
    source_id = ports.record_experience(
        workspace=workspace,
        conversation_ref=ref or uuid.uuid4(),
        owner_text=text or OWNER_TEXTS[0],
        steps=steps if steps is not None else STEPS,
        skills_used=skills_used,
        turn_count=2,
        personal_data=personal_data,
    )
    return ExperienceSource.objects.get(pk=source_id)


def record_many(workspace, count=2, **kwargs):
    return [
        record(workspace, text=OWNER_TEXTS[index % len(OWNER_TEXTS)], **kwargs)
        for index in range(count)
    ]


def new_skill_md(name="haftalik-rapor", body=None):
    body = body or (
        "1. Takvimden bu haftanın etkinliklerini oku.\n"
        "2. Açık görevleri getir.\n"
        "3. İkisini kısa bir haftalık özette birleştir."
    )
    return f'---\nname: {name}\ndescription: "Haftalık rapor isteğinde kullan."\n---\n{body}\n'


def answer(*items):
    return json.dumps({"proposals": list(items)}, ensure_ascii=False)


def new_item(sources, text=None):
    return {
        "action": "new",
        "skill_md": text or new_skill_md(),
        "sources": [str(s.pk) for s in sources],
    }


def patch_item(name, sources, text):
    return {
        "action": "patch",
        "skill": name,
        "skill_md": text,
        "sources": [str(s.pk) for s in sources],
    }


@pytest.fixture
def owner(db):
    return make_owner()


@pytest.fixture
def workspace(owner):
    return personal_of(owner)


@pytest.fixture
def propose_prompt(db):
    MIGRATION.create_prompt_and_budgets(django_apps, None)


@pytest.fixture
def fake_provider(db, settings):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    return ModelProvider.objects.create(
        name="fake-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake-1",
        priority=0,
        personal_data_allowed=True,
    )


@pytest.fixture
def reviewer_answer(monkeypatch):
    def set_answer(text):
        monkeypatch.setattr(fake, "FAKE_SKILLS_PROPOSE_RESPONSE", text)

    return set_answer

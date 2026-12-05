"""Shared fixtures for the Phase 18 D4 learn tests: learn jobs started
through the port (owner, web), the `skills.learn` prompt (seeded by the
ai_core 0018 migration function), a fake provider and a helper that sets
the fake index writer's answer. No test reaches a model or the network."""

import json
from importlib import import_module

import pytest
from django.apps import apps as django_apps

from ai_core.adapters import fake
from core.channels import CHANNEL_WEB
from skills import learn, ports
from skills.models import InstructionSkillVersion
from skills.tests.experience_helpers import fake_provider  # noqa: F401 -- pytest fixture
from skills.tests.helpers import make_owner, personal_of

MIGRATION = import_module("ai_core.migrations.0018_skills_learn_prompt_and_budget")

PAGE_TEXT = (
    "# Kahve demleme\n\n"
    "Filtre kahve için suyu 92-96 derecede kullan. Öğütme orta kalınlıkta olmalı.\n\n"
    "## Oranlar\n\n"
    "Her 250 ml su için 15 gram kahve kullan. Demleme süresi dört dakikadır.\n\n"
    "## Temizlik\n\n"
    "Makineyi ayda bir sirkeli suyla temizle; kireç tadı bozar.\n"
)
URL = "https://example.org/kahve"


def source(text=PAGE_TEXT, url=URL, label=None):
    return {"label": label or url, "url": url, "text": text, "sha256": ports.text_sha256(text)}


def start(workspace, owner, *texts, kind="web"):
    texts = texts or (PAGE_TEXT,)
    if kind == "web":
        sources = [source(text, url=f"{URL}/{index}") for index, text in enumerate(texts)]
    else:
        sources = [
            {"label": "notlar.md", "text": text, "sha256": ports.text_sha256(text)}
            for text in texts
        ]
    return ports.start_learn(
        workspace=workspace, actor=owner, channel=CHANNEL_WEB, sources=sources, kind=kind
    )


def run(workspace, owner, *texts, kind="web"):
    job = start(workspace, owner, *texts, kind=kind)
    return learn.build(job.pk)


def answer(name="kahve-demleme", description="Kahve demleme sorularında kullan.", index=None):
    return json.dumps(
        {
            "name": name,
            "description": description,
            "index": index
            or "Kahve demleme kaynağı. Oranlar ve temizlik için references/part-01.md.",
        },
        ensure_ascii=False,
    )


def learned_version():
    return InstructionSkillVersion.objects.get(proposed_by=InstructionSkillVersion.ProposedBy.LEARN)


@pytest.fixture
def owner(db):
    return make_owner()


@pytest.fixture
def workspace(owner):
    return personal_of(owner)


@pytest.fixture
def learn_prompt(db):
    MIGRATION.create_prompt_and_budgets(django_apps, None)


@pytest.fixture
def learner_answer(monkeypatch):
    def set_answer(text):
        monkeypatch.setattr(fake, "FAKE_SKILLS_LEARN_RESPONSE", text)

    return set_answer

"""Phase 17 D7: the delegate child's two purposes are seeded where the brief
names -- tier, prompt (seed + data migration + prompt pack, kept equal) and
the compression bypass -- and the FakeAdapter answers both."""

import re
from importlib import import_module
from pathlib import Path

import pytest
from django.apps import apps as django_apps
from django.conf import settings

from agents import delegate
from ai_core import compression
from ai_core.adapters.fake import FakeAdapter
from ai_core.management.commands import seed_ai_defaults
from ai_core.models import PromptTemplate

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATION = import_module("ai_core.migrations.0016_agent_delegate_prompts")
SEEDED = {
    delegate.PLANNER_PROMPT: (delegate.PLANNER_PURPOSE, seed_ai_defaults.FRIDAY_AGENT_DELEGATE_V1),
    delegate.SUMMARY_PROMPT: (
        delegate.SUMMARY_PURPOSE,
        seed_ai_defaults.FRIDAY_AGENT_DELEGATE_SUMMARY_V1,
    ),
}


@pytest.mark.parametrize("purpose", [delegate.PLANNER_PURPOSE, delegate.SUMMARY_PURPOSE])
def test_each_purpose_has_a_tier_and_bypasses_compression(purpose):
    assert settings.AI_PURPOSE_TIERS[purpose] == "mid"
    assert purpose in compression.COMPRESSION_BYPASS
    assert purpose not in compression.COMPRESSION_ELIGIBLE


def test_seed_migration_and_prompt_pack_carry_the_same_text():
    doc = (REPO_ROOT / "docs" / "prompts" / "phase-17-agent-tools" / "delegate.md").read_text(
        "utf-8"
    )
    blocks = re.findall(r"```text\n(.*?)\n```", doc, flags=re.DOTALL)
    migrated = {name: (purpose, text) for name, purpose, text in MIGRATION.PROMPTS}
    assert migrated == SEEDED
    for _purpose, text in SEEDED.values():
        assert text in blocks


@pytest.mark.django_db
def test_the_migration_creates_the_prompts_once_and_never_overwrites():
    PromptTemplate.objects.filter(name__in=SEEDED).delete()
    MIGRATION.create_prompts(django_apps, None)
    for name, (purpose, text) in SEEDED.items():
        template = PromptTemplate.objects.get(name=name)
        assert template.purpose == purpose and template.active_version.content == text
    template = PromptTemplate.objects.get(name=delegate.PLANNER_PROMPT)
    version = template.active_version
    version.content = "owner edit"
    version.save(update_fields=["content"])
    MIGRATION.create_prompts(django_apps, None)
    template.refresh_from_db()
    assert template.active_version.content == "owner edit"


def test_the_fake_adapter_answers_both_purposes():
    adapter = FakeAdapter.__new__(FakeAdapter)
    assert delegate.parse_decision(adapter._text_for(delegate.PLANNER_PURPOSE)) == (
        "done",
        None,
        None,
    )
    assert adapter._text_for(delegate.SUMMARY_PURPOSE).strip()

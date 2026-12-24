"""Phase 7b branch 3 (brief D9, ADR-027 decision 5): the
`workshop.build_from_image` prompt and its place in the `workshop` budget.

Prompt: `friday_workshop_build_from_image` (`PromptTemplate.purpose` = the
purpose) with `PromptVersion` 1 read from the pack's
`prompts/friday_workshop_build_from_image.md`, `model_params` `{"max_tokens":
24000, "temperature": 0.2}` -- created only when missing, never edited.

Budget: the purpose is APPENDED to the existing `workshop` AIBudget row's
`purposes` when absent (an append only tightens: the budget then also covers
picture builds); nothing else of an owner-edited row changes, and a missing
row stays missing (`manage.py workshop_seed` re-creates it with all four
purposes). Depends on `workshop` `0004` only: `PromptTemplate` and `AIBudget`
exist since `ai_core` `0001`/`0007` and `0002` already depends on `ai_core`
`0024`; it never waits for the vision fields (`ai_core` `0025`). Reverse is
a no-op for the data (a rollback never deletes an owner-edited row).
"""

from pathlib import Path

from django.db import migrations

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
BUDGET_NAME = "workshop"
PURPOSE = "workshop.build_from_image"
PROMPTS = {
    "friday_workshop_build_from_image": (PURPOSE, {"max_tokens": 24000, "temperature": 0.2}),
}


def create_prompt_and_extend_budget(apps, schema_editor):
    PromptTemplate = apps.get_model("ai_core", "PromptTemplate")
    PromptVersion = apps.get_model("ai_core", "PromptVersion")
    AIBudget = apps.get_model("ai_core", "AIBudget")

    for name, (purpose, params) in PROMPTS.items():
        template, _ = PromptTemplate.objects.get_or_create(name=name, defaults={"purpose": purpose})
        version, _ = PromptVersion.objects.get_or_create(
            template=template,
            version=1,
            defaults={
                "content": (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8").strip(),
                "model_params": dict(params),
                "changelog": "Initial version (Phase 7b branch 3).",
            },
        )
        if template.active_version_id is None:
            template.active_version = version
            template.save(update_fields=["active_version"])

    budget = AIBudget.objects.filter(name=BUDGET_NAME).first()
    if budget is not None:
        purposes = list(budget.purposes or [])
        if PURPOSE not in purposes:
            budget.purposes = [*purposes, PURPOSE]
            budget.save(update_fields=["purposes"])


class Migration(migrations.Migration):
    dependencies = [
        ("workshop", "0004_workshopreference"),
    ]

    operations = [
        migrations.RunPython(create_prompt_and_extend_budget, migrations.RunPython.noop),
    ]

"""Phase 7 branch 2a (brief D5/D6, ADR-026 decisions 5-6): the three Workshop
prompts and the `workshop` AIBudget row, plus `WorkshopCall.routed_by` (the
classify call an `auto` request's build/change call follows).

Prompts: `friday_workshop_classify`, `friday_workshop_build`,
`friday_workshop_change` (`PromptTemplate.purpose` = the purpose), each
with `PromptVersion` 1 whose content is read from the pack's
`prompts/<name>.md` and whose `model_params` set the explicit output cap
and temperature of the brief's D5 table. A new prompt text is a new
version in a later migration, never an edit of version 1.

Budget: created once from settings with `get_or_create` (the ai_core
`0023_image_capability_and_budget` precedent: a migration reading settings
that never overwrites an owner-edited row) -- not by the kernel's
`seed_ai_defaults`, which carries no pack rows. `manage.py workshop_seed`
re-creates a deleted row with the same rules (`apps.modules.workshop.seed`;
a test keeps this copy of the table equal to it). Reverse is a no-op for
the data, so a rollback never deletes an owner-edited row.
"""

from decimal import Decimal, InvalidOperation
from pathlib import Path

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
BUDGET_NAME = "workshop"
PURPOSES = ["workshop.classify", "workshop.change", "workshop.build"]
PROMPTS = {
    "friday_workshop_classify": ("workshop.classify", {"max_tokens": 64, "temperature": 0}),
    "friday_workshop_change": ("workshop.change", {"max_tokens": 8000, "temperature": 0.2}),
    "friday_workshop_build": ("workshop.build", {"max_tokens": 24000, "temperature": 0.2}),
}


def _usd(name, default):
    raw = getattr(settings, name, default)
    if raw in (None, ""):
        return None
    try:
        amount = Decimal(str(raw))
    except InvalidOperation:
        return Decimal(default)
    if not amount.is_finite() or amount < 0:
        return Decimal(default)
    return amount


def create_prompts_and_budget(apps, schema_editor):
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
                "changelog": "Initial version (Phase 7 branch 2a).",
            },
        )
        if template.active_version_id is None:
            template.active_version = version
            template.save(update_fields=["active_version"])

    AIBudget.objects.get_or_create(
        name=BUDGET_NAME,
        defaults={
            "purposes": list(PURPOSES),
            "monthly_limit_usd": _usd("AI_BUDGET_WORKSHOP_MONTHLY_USD", "15"),
            "daily_limit_usd": _usd("AI_BUDGET_WORKSHOP_DAILY_USD", "3"),
            "session_limit_usd": _usd("WORKSHOP_BUILD_CAP_USD", "1.50"),
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ("workshop", "0001_initial"),
        ("ai_core", "0024_provider_tts_language"),
    ]

    operations = [
        migrations.AddField(
            model_name="workshopcall",
            name="routed_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="follow_ups",
                to="workshop.workshopcall",
            ),
        ),
        migrations.RunPython(create_prompts_and_budget, migrations.RunPython.noop),
    ]

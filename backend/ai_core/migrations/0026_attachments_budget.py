"""Phase 22 branch 2 (brief D5, ADR-028 decision 5): the `attachments`
AIBudget row over `chat.vision` and `chat.document` (10 USD a month, 2 USD a
day by default). Created once, like the `seed_ai_defaults` rows: an existing
row (the owner edited it) is never touched; a test keeps the defaults equal
to `seed_ai_defaults`. Reverse is a no-op, so a rollback never deletes it."""

from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import migrations

BUDGET_NAME = "attachments"
PURPOSES = ["chat.vision", "chat.document"]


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


def create_budget(apps, schema_editor):
    AIBudget = apps.get_model("ai_core", "AIBudget")
    AIBudget.objects.get_or_create(
        name=BUDGET_NAME,
        defaults={
            "purposes": list(PURPOSES),
            "monthly_limit_usd": _usd("AI_BUDGET_ATTACHMENTS_MONTHLY_USD", "10"),
            "daily_limit_usd": _usd("AI_BUDGET_ATTACHMENTS_DAILY_USD", "2"),
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ("ai_core", "0025_provider_image_inputs"),
    ]

    operations = [
        migrations.RunPython(create_budget, migrations.RunPython.noop),
    ]

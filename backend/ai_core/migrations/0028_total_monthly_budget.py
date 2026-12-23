"""Phase 23 D3 (ADR-023): the `total_monthly` AIBudget row over every gateway
call (`purposes` `["*"]`, 10 USD a month by default). Created once, like the
`seed_ai_defaults` rows: an existing row is never touched. An empty or
unreadable setting means 10 USD, never "no cap"; a test keeps the defaults
equal to `seed_ai_defaults`. Reverse is a no-op, so a rollback never deletes
the owner's row."""

from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import migrations

BUDGET_NAME = "total_monthly"
PURPOSES = ["*"]
DEFAULT = Decimal("10")


def _monthly_usd():
    raw = getattr(settings, "AI_BUDGET_TOTAL_MONTHLY_USD", "")
    try:
        amount = Decimal(str(raw).strip())
    except InvalidOperation:
        return DEFAULT
    if not amount.is_finite() or not 0 <= amount < 1_000_000:
        return DEFAULT
    return amount if amount == amount.quantize(Decimal("0.0001")) else DEFAULT


def create_budget(apps, schema_editor):
    AIBudget = apps.get_model("ai_core", "AIBudget")
    AIBudget.objects.get_or_create(
        name=BUDGET_NAME,
        defaults={"purposes": list(PURPOSES), "monthly_limit_usd": _monthly_usd()},
    )


class Migration(migrations.Migration):
    dependencies = [
        ("ai_core", "0027_provider_upstreams"),
    ]

    operations = [
        migrations.RunPython(create_budget, migrations.RunPython.noop),
    ]

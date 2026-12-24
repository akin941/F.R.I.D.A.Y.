"""Phase 19 branch 4 (D7, ADR-023): the image capability, per-image price and
ceiling on `ModelProvider`, and the `image` AIBudget row over
`image.generate` (3 USD a month, 0.5 USD a day by default).

The brief reserved `0020` for this migration; branch 1a took `0020`, so it
is the next free number. The budget is created once, like the
`seed_ai_defaults` rows (the `0012`/`0019` pattern): an existing row (the
owner edited it in the admin) is never touched; a test keeps the defaults
equal to `seed_ai_defaults`. Reverse is a no-op for the data so a rollback
never deletes an owner-edited row."""

from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import migrations, models

BUDGET_NAME = "image"
PURPOSE = "image.generate"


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
            "purposes": [PURPOSE],
            "monthly_limit_usd": _usd("AI_BUDGET_IMAGE_MONTHLY_USD", "3"),
            "daily_limit_usd": _usd("AI_BUDGET_IMAGE_DAILY_USD", "0.5"),
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ("ai_core", "0022_provider_key_pools"),
    ]

    operations = [
        migrations.AlterField(
            model_name="modelprovider",
            name="capability",
            field=models.CharField(
                choices=[
                    ("chat", "Chat"),
                    ("embedding", "Embedding"),
                    ("stt", "Stt"),
                    ("tts", "Tts"),
                    ("image", "Image"),
                ],
                default="chat",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="modelprovider",
            name="price_per_image",
            field=models.DecimalField(
                decimal_places=4,
                default=0,
                help_text="USD; verify against the provider's current price list.",
                max_digits=10,
            ),
        ),
        migrations.AddField(
            model_name="modelprovider",
            name="ceiling_price_per_image",
            field=models.DecimalField(
                blank=True,
                decimal_places=4,
                help_text=(
                    "Worst-case USD per generated image used for budget reservations "
                    "(estimate = max(price, ceiling)); verify against the provider's current "
                    "price list."
                ),
                max_digits=10,
                null=True,
            ),
        ),
        migrations.RunPython(create_budget, migrations.RunPython.noop),
    ]

"""Phase 19 branch 1a (ADR-023, brief D2/D3).

- `ModelUsage.call_id` / `attempt` / `is_final`: one row per provider
  attempt from now on. No data rewrite: every existing row was the one row
  of its call, so the column defaults are exactly right for it -- final
  (`is_final=True`), first attempt (`attempt=1`), no call id (null).
- `ModelProvider.locality`, backfilled from data, never from names: the
  rule is `ai_core.routing.effective_locality(row, declared="local")` --
  fake rows and rows whose `base_url` host is loopback (or
  `host.docker.internal`) become local; everything else, an empty
  `base_url` and `.local` names included, stays cloud.

The backfill deliberately imports `ai_core.routing` instead of copying the
loopback rule (the brief's "one function, used everywhere" -- the backfill
included). The function is pure and depends only on the `provider_type`
and `base_url` columns, which the historical model has. Reverse leaves the
rows alone (the column is dropped by the AddField reverse anyway).
"""

from django.db import migrations, models

from ai_core.routing import LOCAL, effective_locality


def backfill_locality(apps, schema_editor):
    ModelProvider = apps.get_model("ai_core", "ModelProvider")
    for provider in ModelProvider.objects.all():
        locality = effective_locality(provider, declared=LOCAL)
        if provider.locality != locality:
            provider.locality = locality
            provider.save(update_fields=["locality"])


class Migration(migrations.Migration):
    dependencies = [
        ("ai_core", "0019_intents_draft_prompt_and_budget"),
    ]

    operations = [
        migrations.AddField(
            model_name="modelprovider",
            name="locality",
            field=models.CharField(
                choices=[("local", "Local"), ("cloud", "Cloud")], default="cloud", max_length=10
            ),
        ),
        migrations.AddField(
            model_name="modelusage",
            name="attempt",
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="modelusage",
            name="call_id",
            field=models.UUIDField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name="modelusage",
            name="is_final",
            field=models.BooleanField(default=True),
        ),
        migrations.RunPython(backfill_locality, migrations.RunPython.noop),
    ]

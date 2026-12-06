"""Phase 19 branch 1a (ADR-023, brief D2/D3).

- `ModelUsage.call_id` / `attempt` / `is_final`: one row per provider
  attempt from now on. No data rewrite: every existing row was the one row
  of its call, so the column defaults are exactly right for it -- final
  (`is_final=True`), first attempt (`attempt=1`), no call id (null).
- `ModelProvider.locality`, backfilled from data, never from names: the
  rule of `ai_core.routing.effective_locality(row, declared="local")` --
  fake rows and rows whose `base_url` host is loopback (or
  `host.docker.internal`) become local; everything else, an empty
  `base_url` and `.local` names included, stays cloud.

The backfill uses a FROZEN private copy of the rule as it stood when this
migration was written (migrations must not import application code that
can change later). `ai_core.routing.effective_locality` stays the one
runtime implementation; `ai_core/tests/test_locality.py` pins this copy
against it. Reverse leaves the rows alone (the column is dropped by the
AddField reverse anyway).
"""

import ipaddress
from urllib.parse import urlsplit

from django.db import migrations, models

_LOCAL_HOST_NAMES = frozenset({"localhost", "host.docker.internal"})


def _host_is_local(base_url):
    try:
        host = (urlsplit(str(base_url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in _LOCAL_HOST_NAMES:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


def locality_from_data(provider_type, base_url):
    """Frozen copy of `effective_locality(row, declared="local")` (2026-12-06)."""
    if provider_type == "fake":
        return "local"
    return "local" if _host_is_local(base_url) else "cloud"


def backfill_locality(apps, schema_editor):
    ModelProvider = apps.get_model("ai_core", "ModelProvider")
    for provider in ModelProvider.objects.all():
        locality = locality_from_data(provider.provider_type, provider.base_url)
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

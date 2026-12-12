"""Phase 20 D3: fill the denormalised trigger columns from each live,
enabled flow's approved version (the rule of `flows.triggers.sync_trigger`,
inlined: a migration never imports app code). `next_run_at` is left as it
is (the schedule cursor already holds it). Reverse: nothing to undo (the
schema migration's reverse drops the columns)."""

from django.db import migrations


def fill(apps, schema_editor):
    Flow = apps.get_model("flows", "Flow")
    FlowVersion = apps.get_model("flows", "FlowVersion")
    approved = {}
    for version in FlowVersion.objects.filter(status="approved").order_by("number"):
        approved[version.flow_id] = version
    for flow in Flow.objects.filter(enabled=True, deleted_at__isnull=True):
        version = approved.get(flow.pk)
        trigger = (version.definition or {}).get("trigger") if version else None
        if not isinstance(trigger, dict) or not isinstance(trigger.get("kind"), str):
            continue
        fields = {"trigger_kind": trigger["kind"][:10]}
        if trigger["kind"] == "event":
            fields.update(
                trigger_event=str(trigger.get("event") or "")[:80],
                trigger_subject=str(trigger.get("subject") or "")[:128],
                trigger_condition=str(trigger.get("condition") or "")[:80],
            )
        Flow.objects.filter(pk=flow.pk).update(**fields)


class Migration(migrations.Migration):
    dependencies = [("flows", "0006_p20_event_triggers")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]

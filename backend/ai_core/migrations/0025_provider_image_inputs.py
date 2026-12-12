"""Phase 7b branch 2 (brief D5/D6, ADR-027 decision 3): the per-row image
input flags `ModelProvider.supports_vision` (chat rows) and
`supports_image_reference` (image rows), default False -- no real row is
ever flagged here.

The data step flags the two FAKE rows for installs that already have them
(`seed_ai_defaults` creates them with `get_or_create`, so its new creation
defaults never reach an existing row): `fake-local` (a fake chat row) gets
`supports_vision`, `fake-image-local` (a fake image row) gets
`supports_image_reference`. Only a row of exactly that name, provider type
`fake` and capability is touched -- a fake row is in-process and cannot
leak; any other row, a real one named alike included, is never touched. A
fresh test database has no rows (tests create or flag their own)."""

from django.db import migrations, models

FAKE_ROWS = (
    ("fake-local", "chat", "supports_vision"),
    ("fake-image-local", "image", "supports_image_reference"),
)


def flag_fake_rows(apps, schema_editor):
    ModelProvider = apps.get_model("ai_core", "ModelProvider")
    for name, capability, field in FAKE_ROWS:
        ModelProvider.objects.filter(
            name=name, provider_type="fake", capability=capability
        ).update(**{field: True})


class Migration(migrations.Migration):
    dependencies = [
        ("ai_core", "0024_provider_tts_language"),
    ]

    operations = [
        migrations.AddField(
            model_name="modelprovider",
            name="supports_vision",
            field=models.BooleanField(
                default=False,
                help_text="Chat rows: may receive pictures (complete(images=...)); changed "
                "only by manage.py set_provider_image_inputs.",
            ),
        ),
        migrations.AddField(
            model_name="modelprovider",
            name="supports_image_reference",
            field=models.BooleanField(
                default=False,
                help_text="Image rows: may receive a reference image "
                "(generate_image(reference_image=...)); changed only by manage.py "
                "set_provider_image_inputs.",
            ),
        ),
        migrations.RunPython(flag_fake_rows, migrations.RunPython.noop),
    ]

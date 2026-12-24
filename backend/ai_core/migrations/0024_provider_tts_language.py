"""Phase 19 branch 5 (ADR-023 D8): `ModelProvider.tts_language` and its
backfill. Every existing TTS row gets the language its model id names
(`speaches-ai/piper-tr_TR-dfki-medium` -> `tr`); any other row, and a TTS
row whose model id names no Piper locale (a cloud voice such as
`openai/gpt-4o-mini-tts`, the fake), stays "" (= any language). From data,
never names. The rule is a frozen private copy of
`ai_core.voices.tts_language_of` (migrations never import app code); a test
pins the two together."""

import re

from django.db import migrations, models

_PIPER_LOCALE = re.compile(r"(?:^|[/-])([a-z]{2,3})_[A-Z]{2}-")


def _tts_language_of(model_id):
    match = _PIPER_LOCALE.search(str(model_id or ""))
    return match.group(1) if match else ""


def backfill(apps, schema_editor):
    ModelProvider = apps.get_model("ai_core", "ModelProvider")
    for provider in ModelProvider.objects.filter(capability="tts", tts_language=""):
        language = _tts_language_of(provider.model_id)
        if language:
            provider.tts_language = language
            provider.save(update_fields=["tts_language"])


class Migration(migrations.Migration):
    dependencies = [
        ("ai_core", "0023_image_capability_and_budget"),
    ]

    operations = [
        migrations.AddField(
            model_name="modelprovider",
            name="tts_language",
            field=models.CharField(
                blank=True,
                default="",
                help_text="TTS rows only: the language this voice speaks (e.g. tr, en); "
                "empty = any language.",
                max_length=8,
            ),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]

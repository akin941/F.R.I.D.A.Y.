"""Phase 19 branch 5 (ADR-023 D8): preflight `voice_catalogue`, part of
`check_voice_config` -- read-only, no model call. Every extra voice row and
every owner voice preference names an eligible TTS row; a broken one is a
WARN (the route serves). `VoicePreference` is reached through the app
registry, as the check does (`voice` is a leaf `ops` may not import)."""

from io import StringIO

import pytest
from django.apps import apps
from django.core.management import call_command

from accounts.services import register_user
from ai_core.models import ModelProvider, ModelUsage
from ops import preflight
from ops.preflight import PASS, WARN, CheckResult

pytestmark = pytest.mark.django_db

EXTRA = "tr:speaches-ai/piper-tr_TR-fahrettin-medium"
EXTRA_ROW = "voice-tts-tr-tr-fahrettin-medium"


def _catalogue():
    return {r.name: r for r in preflight.check_voice_config()}["voice_catalogue"]


def _prefer(language, provider, voice=""):
    owner = register_user(email=f"{language}{provider}@test.dev", password="Str0ngDevPass!42")
    workspace = owner.owned_workspaces.get(type="personal")
    return apps.get_model("voice", "VoicePreference").objects.create(
        workspace=workspace, language=language, provider=provider, voice=voice
    )


@pytest.fixture
def seeded(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "voice-tts-local"}, "en": {}}
    settings.VOICE_STT_LANGUAGE = "tr"
    settings.VOICE_TTS_EXTRA_VOICES = EXTRA
    monkeypatch.setenv("VOICE_API_KEY", "voice-local")
    monkeypatch.setenv("VOICE_BASE_URL", "http://127.0.0.1:8000/v1")
    call_command("seed_ai_defaults", stdout=StringIO())
    return settings


def test_nothing_configured_passes(settings):
    settings.VOICE_TTS_EXTRA_VOICES = ""
    assert _catalogue() == CheckResult("voice_catalogue", PASS, "no extra voices or preferences")


def test_a_seeded_extra_voice_and_a_good_preference_pass(seeded):
    _prefer("tr", EXTRA_ROW)
    _prefer("en", "fake-tts-local")
    assert _catalogue() == CheckResult(
        "voice_catalogue",
        PASS,
        f"tr: {EXTRA_ROW}, preference en -> fake-tts-local, preference tr -> {EXTRA_ROW}",
    )
    assert not ModelUsage.objects.exists()


def test_broken_entries_and_preferences_warn(seeded, monkeypatch):
    seeded.VOICE_TTS_EXTRA_VOICES = EXTRA + ",bad,de:x/piper-de_DE-thorsten-high"
    _prefer("tr", "typo-tts")
    _prefer("en", "voice-tts-local")  # speaks Turkish
    _prefer("tr", "fake-tts-local", voice="alloy")  # not on a closed list
    _prefer("tr", "openrouter-tts")  # seeded disabled
    result = _catalogue()
    assert result.status == WARN
    for fragment in (
        "malformed VOICE_TTS_EXTRA_VOICES: bad",
        "voice-tts-de-de-thorsten-high: no row (VOICE_API_KEY + seed_ai_defaults)",
        "preference tr -> typo-tts: no TTS row",
        "preference en -> voice-tts-local: row speaks tr",
        "preference tr -> fake-tts-local: voice alloy not offered",
        "preference tr -> openrouter-tts: not eligible (disabled)",
    ):
        assert fragment in result.detail
    assert result.detail.endswith("(route fallback)")


def test_an_extra_voice_whose_row_was_turned_off_warns(seeded):
    ModelProvider.objects.filter(name=EXTRA_ROW).update(is_active=False)
    result = _catalogue()
    assert result.status == WARN
    assert f"{EXTRA_ROW}: not eligible (disabled)" in result.detail


def test_an_extra_voice_in_a_language_without_a_route_warns(seeded):
    seeded.VOICE_TTS_ROUTES = {"tr": {"provider": "voice-tts-local"}}
    seeded.VOICE_TTS_EXTRA_VOICES = "en:speaches-ai/piper-en_GB-alan-low"
    call_command("seed_ai_defaults", stdout=StringIO())
    result = _catalogue()
    assert result.status == WARN
    assert "voice-tts-en-gb-alan-low: language en has no route" in result.detail


def test_a_preference_for_a_language_without_a_route_warns(seeded):
    """A saved choice whose language left `VOICE_TTS_ROUTES` (and is not the
    STT language) is never asked for by a voice turn: the owner is told."""
    _prefer("en", "fake-tts-local")
    seeded.VOICE_TTS_ROUTES = {"tr": {"provider": "voice-tts-local"}}
    result = _catalogue()
    assert result.status == WARN
    assert "preference en -> fake-tts-local: language en has no route" in result.detail
    assert not ModelUsage.objects.exists()


def test_the_closed_voice_list_comes_from_ai_core(seeded, monkeypatch):
    """`openrouter-tts`'s closed list is read through `ai_core.voices`, the
    same helper `voice` uses: an id on it passes, one off it warns. The row
    is made eligible with a placeholder key value (no call is made)."""
    row = ModelProvider.objects.get(name="openrouter-tts")
    row.is_active, row.personal_data_allowed = True, True
    row.base_url = "https://audio.example.test/v1"  # D2: never eligible on OpenRouter
    row.save(update_fields=["is_active", "personal_data_allowed", "base_url"])
    monkeypatch.setenv(row.api_key_env_var, "placeholder-not-a-key")
    seeded.OPENROUTER_TTS_VOICES = ["alloy", "nova"]
    _prefer("tr", "openrouter-tts", voice="nova")
    _prefer("en", "openrouter-tts", voice="echo")
    result = _catalogue()
    assert result.status == WARN
    assert "preference en -> openrouter-tts: voice echo not offered" in result.detail
    assert "preference tr -> openrouter-tts" not in result.detail.split("(route fallback)")[0]
    assert not ModelUsage.objects.exists()

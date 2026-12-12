"""Phase 19 branch 5 (ADR-023 D8): extra TTS voice rows and the gateway's
`preference` argument.

- `ai_core.voices`: `VOICE_TTS_EXTRA_VOICES` parsing, row names, the
  language a model id names, the 0024 backfill's frozen copy pinned to it;
- `seed_ai_defaults`: one local, personal-allowed, free row per extra voice
  (only with `VOICE_API_KEY`), created once;
- `synthesize(preference=...)`: tried before the route, only among eligible
  rows (never widens the set), its voice id only to its own row, L2 keeps a
  local preferred voice local, L3 and the chain still apply, and no
  preference is exactly today's route selection;
- `eligible_providers`: the rows the catalogue may offer.

Every call is served by a recording `FakeAdapter` patched in at
`ai_core.gateway.get_adapter` -- no network, no key (a placeholder value in
a test-only env var)."""

import importlib
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command

from accounts.services import register_user
from ai_core import voices
from ai_core.adapters.base import AdapterError
from ai_core.adapters.fake import FakeAdapter
from ai_core.exceptions import NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider, ModelUsage

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_VOICE_KEY"
TTS = ModelProvider.Capability.TTS
LOCAL_URL = "http://127.0.0.1:8000/v1"
CLOUD_URL = "https://cloud.example.test/v1"


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_MAX_RETRIES = 0
    settings.AI_PURPOSE_TIERS = {}
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset()
    settings.VOICE_TTS_VOICE = "default-voice"
    settings.VOICE_TTS_ROUTES = {}
    settings.VOICE_TTS_PROVIDER_PARAMS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-not-a-key")
    cache.clear()
    return settings


class Recording(FakeAdapter):
    calls = []
    failures = set()

    def synthesize(self, text, *, params=None, purpose=""):
        Recording.calls.append((self.provider.name, dict(params or {})))
        if self.provider.name in Recording.failures:
            raise AdapterError("provider_error", retryable=False)
        return super().synthesize(text, params=params, purpose=purpose)


@pytest.fixture(autouse=True)
def recording(monkeypatch):
    Recording.calls = []
    Recording.failures = set()
    monkeypatch.setattr(
        "ai_core.gateway.get_adapter", lambda provider, **kw: Recording(provider, **kw)
    )
    return Recording


@pytest.fixture
def user():
    return register_user(email="tts@test.dev", password="Str0ngDevPass!42", name="T")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


def row(name, *, priority, local=True, allowed=True, active=True, language=""):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=TTS,
        model_id=f"{name}-model",
        api_key_env_var=KEY_ENV,
        base_url=LOCAL_URL if local else CLOUD_URL,
        locality="local" if local else "cloud",
        priority=priority,
        personal_data_allowed=allowed,
        is_active=active,
        tts_language=language,
    )


def speak(user, workspace, language="tr", **kwargs):
    return InferenceGateway().synthesize(
        "voice.tts",
        "Merhaba.",
        params={"language": language},
        actor=user,
        workspace=workspace,
        **kwargs,
    )


def served():
    return [name for name, _ in Recording.calls]


# --- ai_core.voices -----------------------------------------------------------


def test_parse_extra_voices_rows_and_rejections():
    entries, rejected = voices.parse_extra_voices(
        " tr:speaches-ai/piper-tr_TR-fahrettin-medium, EN:speaches-ai/piper-en_GB-alan-low,"
        "bad, x:y, tr:, de:a b, tr:other/piper-tr_TR-fahrettin-medium, tr:x/local,,"
    )
    assert [(v.language, v.model_id, v.row_name) for v in entries] == [
        ("tr", "speaches-ai/piper-tr_TR-fahrettin-medium", "voice-tts-tr-tr-fahrettin-medium"),
        ("en", "speaches-ai/piper-en_GB-alan-low", "voice-tts-en-gb-alan-low"),
    ]
    # malformed, a one-letter language, an empty or spaced model id, a
    # duplicate row name, and a base row's reserved name
    assert rejected == [
        "bad",
        "x:y",
        "tr:",
        "de:a b",
        "tr:other/piper-tr_TR-fahrettin-medium",
        "tr:x/local",
    ]


def test_language_and_label_of_a_model_id():
    assert voices.tts_language_of("speaches-ai/piper-tr_TR-dfki-medium") == "tr"
    assert voices.tts_language_of("piper-en_US-lessac-medium") == "en"
    assert voices.tts_language_of("openai/gpt-4o-mini-tts") == ""
    assert voices.tts_language_of("fake-tts-1") == ""
    assert voices.label_for("speaches-ai/piper-tr_TR-dfki-medium") == "tr_TR-dfki-medium"
    assert voices.row_name_for("a/B_C.D") == "voice-tts-b-c-d"


def test_languages_are_the_routes_plus_the_stt_language(settings):
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "voice-tts-local"}, "en": {}}
    settings.VOICE_STT_LANGUAGE = "de"
    assert voices.languages() == ["de", "en", "tr"]
    settings.VOICE_STT_LANGUAGE = ""
    settings.VOICE_TTS_ROUTES = {}
    assert voices.languages() == []


def test_voice_ids_are_a_closed_list_only_for_openrouter_tts(settings):
    settings.OPENROUTER_TTS_VOICES = ["alloy", "nova"]
    assert voices.OPENROUTER_TTS_ROW == "openrouter-tts"
    assert voices.voice_ids_for("openrouter-tts") == ["alloy", "nova"]
    assert voices.voice_ids_for("voice-tts-local") == []
    assert voices.voice_ids_for("") == []
    settings.OPENROUTER_TTS_VOICES = []
    assert voices.voice_ids_for("openrouter-tts") == []


def test_the_backfill_rule_is_a_frozen_copy_of_tts_language_of():
    migration = importlib.import_module("ai_core.migrations.0024_provider_tts_language")
    for model_id in (
        "speaches-ai/piper-tr_TR-dfki-medium",
        "speaches-ai/piper-en_US-lessac-medium",
        "piper-de_DE-thorsten-high",
        "openai/gpt-4o-mini-tts",
        "fake-tts-1",
        "",
    ):
        assert migration._tts_language_of(model_id) == voices.tts_language_of(model_id)


# --- seed ---------------------------------------------------------------------


def test_seed_creates_one_local_free_row_per_extra_voice(settings, monkeypatch):
    monkeypatch.setenv("VOICE_API_KEY", "voice-local")
    monkeypatch.setenv("VOICE_BASE_URL", LOCAL_URL)
    settings.VOICE_TTS_EXTRA_VOICES = (
        "tr:speaches-ai/piper-tr_TR-fahrettin-medium,en:speaches-ai/piper-en_GB-alan-low,bad"
    )
    call_command("seed_ai_defaults", stdout=StringIO())
    rows = {
        p.name: p
        for p in ModelProvider.objects.filter(name__startswith="voice-tts-").order_by("name")
    }
    extra = rows["voice-tts-tr-tr-fahrettin-medium"]
    assert extra.capability == TTS
    assert extra.model_id == "speaches-ai/piper-tr_TR-fahrettin-medium"
    assert extra.base_url == LOCAL_URL
    assert extra.api_key_env_var == "VOICE_API_KEY"
    assert extra.locality == ModelProvider.Locality.LOCAL
    assert extra.personal_data_allowed is True
    assert extra.is_priced is False
    assert extra.priority >= 7
    assert extra.tts_language == "tr"
    assert rows["voice-tts-en-gb-alan-low"].tts_language == "en"
    assert rows["voice-tts-en-gb-alan-low"].priority > extra.priority
    # The base rows carry their language too.
    assert rows["voice-tts-local"].tts_language == "tr"
    assert rows["voice-tts-local-en"].tts_language == "en"
    # Created once: the owner's edit survives a re-seed.
    ModelProvider.objects.filter(pk=extra.pk).update(priority=42, tts_language="")
    call_command("seed_ai_defaults", stdout=StringIO())
    extra.refresh_from_db()
    assert (extra.priority, extra.tts_language) == (42, "")


def test_seed_adds_no_extra_voice_without_the_local_speech_server(settings, monkeypatch):
    monkeypatch.delenv("VOICE_API_KEY", raising=False)
    settings.VOICE_TTS_EXTRA_VOICES = "tr:speaches-ai/piper-tr_TR-fahrettin-medium"
    call_command("seed_ai_defaults", stdout=StringIO())
    assert not ModelProvider.objects.filter(name__startswith="voice-tts-").exists()


# --- synthesize(preference=...) -----------------------------------------------


def test_no_preference_is_todays_route(settings, user, workspace):
    row("a", priority=1)
    row("b", priority=5)
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "b", "voice": "route-voice"}}
    speak(user, workspace)
    speak(user, workspace, preference=None)
    speak(user, workspace, preference={"provider": "", "voice": ""})
    assert served() == ["b", "b", "b"]
    assert {params["voice"] for _, params in Recording.calls} == {"route-voice"}
    assert set(ModelUsage.objects.values_list("routing_reason", flat=True)) == {"route:tr"}
    assert all("tts_preference" not in u.context_report for u in ModelUsage.objects.all())


def test_preference_wins_over_the_route_with_its_own_voice(settings, user, workspace):
    row("a", priority=1)
    row("b", priority=5)
    row("c", priority=9)
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "b", "voice": "route-voice"}}
    result = speak(user, workspace, preference={"provider": "c", "voice": "chosen"})
    assert served() == ["c"]
    assert Recording.calls[0][1]["voice"] == "chosen"
    assert result.usage.routing_reason == "preference:tr"
    assert result.usage.context_report["tts_preference"] == "c"
    assert result.usage.context_report["tts_route"] == "b"


def test_a_failing_preference_falls_back_to_the_route_without_its_voice(settings, user, workspace):
    row("a", priority=1)
    row("b", priority=5)
    row("c", priority=9)
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "b", "voice": "route-voice"}}
    Recording.failures = {"c"}
    result = speak(user, workspace, preference={"provider": "c", "voice": "chosen"})
    assert served() == ["c", "b"]
    # A voice id belongs to one row: the route row gets the route's voice.
    assert Recording.calls[1][1]["voice"] == "route-voice"
    assert result.usage.provider.name == "b"
    assert result.usage.routing_reason == "fallback:1"


@pytest.mark.parametrize(
    "ineligible",
    [
        {"allowed": False, "local": False},  # L1: not personal-data-allowed
        {"active": False},
    ],
)
def test_an_ineligible_preference_never_widens_the_set(settings, user, workspace, ineligible):
    row("a", priority=1)
    row("b", priority=5)
    row("chosen", priority=0, **ineligible)
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "b", "voice": "route-voice"}}
    result = speak(user, workspace, preference={"provider": "chosen", "voice": "x"})
    assert served() == ["b"]
    assert Recording.calls[0][1]["voice"] == "route-voice"
    assert result.usage.routing_reason == "route:tr"


def test_an_unknown_preference_falls_to_the_route(settings, user, workspace):
    row("a", priority=1)
    row("b", priority=5)
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "b"}}
    assert speak(user, workspace, preference={"provider": "nope"}).usage.provider.name == "b"


def test_l2_a_local_preferred_voice_never_falls_back_to_cloud(settings, user, workspace):
    row("local-voice", priority=9, local=True)
    row("cloud-voice", priority=1, local=False, allowed=True)
    settings.VOICE_TTS_ROUTES = {"tr": {"provider": "cloud-voice"}}
    Recording.failures = {"local-voice"}
    with pytest.raises(Exception):  # noqa: B017 -- the final failure row is what matters
        speak(user, workspace, preference={"provider": "local-voice"})
    assert served() == ["local-voice"]
    final = ModelUsage.objects.get(is_final=True)
    assert {"provider": "cloud-voice", "skipped": "cloud_after_local"} in final.context_report[
        "attempts"
    ]


def test_a_cloud_preferred_voice_is_followed_as_before(settings, user, workspace):
    # A personal-allowed cloud primary is L1 only (the owner's d2 toggle).
    row("cloud-voice", priority=9, local=False, allowed=True)
    row("local-voice", priority=1, local=True)
    Recording.failures = {"cloud-voice"}
    result = speak(user, workspace, preference={"provider": "cloud-voice"})
    assert served() == ["cloud-voice", "local-voice"]
    assert result.usage.provider.name == "local-voice"


def test_l3_drops_a_cloud_preference(settings, user, workspace):
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset({"voice.tts"})
    row("cloud-voice", priority=1, local=False, allowed=True)
    row("local-voice", priority=5, local=True)
    result = speak(user, workspace, preference={"provider": "cloud-voice"})
    assert served() == ["local-voice"]
    assert result.usage.routing_reason == "only_provider"


def test_l3_with_only_a_cloud_preference_fails_closed(settings, user, workspace):
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset({"voice.tts"})
    row("cloud-voice", priority=1, local=False, allowed=True)
    with pytest.raises(NoProviderAvailable):
        speak(user, workspace, preference={"provider": "cloud-voice"})
    assert served() == []


def test_a_chain_bounds_the_preference(settings, user, workspace):
    row("a", priority=1)
    row("b", priority=2)
    row("outside", priority=3)
    settings.AI_ROUTING_CHAINS = {"voice.tts": ["a", "b"]}
    result = speak(user, workspace, preference={"provider": "b", "voice": "v"})
    assert served() == ["b"]
    assert result.usage.routing_reason == "preference:tr"
    Recording.calls = []
    # A row outside the chain is not a candidate, preferred or not.
    result = speak(user, workspace, preference={"provider": "outside"})
    assert served() == ["a"]
    assert result.usage.routing_reason == "chain:0"


def test_a_pinned_call_applies_the_preference_voice_to_its_row(settings, user, workspace):
    row("a", priority=1)
    row("b", priority=5)
    result = speak(user, workspace, only_provider="b", preference={"provider": "b", "voice": "v"})
    assert served() == ["b"]
    assert Recording.calls[0][1]["voice"] == "v"
    assert result.usage.routing_reason == "pinned"


# --- eligible_providers ------------------------------------------------------


def test_eligible_providers_is_l1_l3_and_chain(settings):
    row("local-tr", priority=1, language="tr")
    row("cloud-ok", priority=2, local=False, allowed=True)
    row("cloud-no", priority=3, local=False, allowed=False)
    row("off", priority=4, active=False)
    gateway = InferenceGateway()

    def names(**kwargs):
        return [
            p.name
            for p in gateway.eligible_providers(purpose="voice.tts", capability=TTS, **kwargs)
        ]

    assert names() == ["local-tr", "cloud-ok"]
    assert names(local_only=True) == ["local-tr"]
    settings.AI_ROUTING_CHAINS = {"voice.tts": ["cloud-ok"]}
    assert names() == ["cloud-ok"]
    assert not ModelUsage.objects.exists()

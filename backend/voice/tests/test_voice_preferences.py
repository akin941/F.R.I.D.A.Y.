"""Phase 19 branch 5 (ADR-023 D8): the voice catalogue, the owner's voice
preference and the preview.

- role x endpoint for `GET /voice/voices`, `PUT /voice/preferences` and
  `POST /voice/voices/preview`: only the owner's web session; every PAT
  kind, a node secret and the node voice token are refused by
  authentication (401); a member and a viewer of a company workspace, an
  outsider and an agent are refused (403), anonymous 401 -- and a refusal
  changes nothing (no preference, no audit row, no model call);
- personal workspace only: a company workspace is a 403 `personal_only`,
  another person's workspace a 404; a preference never crosses a workspace;
- a preference can only name an eligible row that speaks the language (and
  a voice id on its closed list); a change writes exactly one
  `voice.preference_changed` row (no audio, no text), a no-op none;
- `synthesize_sentence` (web and live node voice) uses the preference; an
  ineligible one falls back to the route; no utterance writes an audit row;
- the preview speaks the language's fixed sentence through `voice.tts`,
  pinned, budgeted and throttled.

No real speech model: fake rows through the real gateway."""

from decimal import Decimal

import pytest
from django.conf import settings as django_settings
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import (
    SESSIONS_URL,
    bearer,
    make_pat,
    mint_token,
    pair_node,
)
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from assistant.models import Conversation
from audit.models import AuditLog
from voice.models import VoicePreference
from voice.preferences import AUDIT_PREFERENCE_CHANGED
from voice.tests.conftest import PASSWORD, SPEECH, TRANSCRIPTIONS, make_wav
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

VOICES = "/api/v1/voice/voices"
PREVIEW = "/api/v1/voice/voices/preview"
PREFERENCES = "/api/v1/voice/preferences"
TTS = ModelProvider.Capability.TTS


def _tts(name, *, priority, language="", allowed=True, active=True, **extra):
    return ModelProvider.objects.create(
        name=name,
        provider_type=extra.pop("provider_type", ModelProvider.ProviderType.FAKE),
        capability=TTS,
        model_id=extra.pop("model_id", f"{name}-model"),
        priority=priority,
        personal_data_allowed=allowed,
        is_active=active,
        tts_language=language,
        **extra,
    )


@pytest.fixture
def rows(speech_providers):
    """`fake-tts-local` (any language, priority 0) from the shared
    fixture, plus a Turkish and an English voice and two rows the gateway
    never selects for audio."""
    return {
        "tr": _tts("voice-tts-tr-alt", priority=7, language="tr"),
        "en": _tts("voice-tts-en-alt", priority=8, language="en"),
        "cloud": _tts("cloud-tts", priority=9, allowed=False),
        "off": _tts("off-tts", priority=10, active=False),
    }


@pytest.fixture
def firm(owner):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    return firm


def _firm_user(firm, email, role):
    user = register_user(email=email, password=PASSWORD, name=role)
    WorkspaceMember.objects.create(workspace=firm, user=user, role=role)
    return user


@pytest.fixture
def principals(owner, workspace, firm, web_client):
    _, secret = pair_node(owner)
    node_voice = mint_token(secret)

    def make(principal):
        if principal == "owner-web":
            return web_client(owner)
        if principal.startswith("owner-pat-"):
            return bearer(make_pat(owner, workspace, principal.removeprefix("owner-pat-"))[0])
        if principal == "node-secret":
            return bearer(secret)
        if principal == "node-voice":
            return bearer(node_voice)
        if principal == "firm-member":
            return web_client(_firm_user(firm, "member@test.dev", WorkspaceMember.Role.MEMBER))
        if principal == "firm-viewer":
            return web_client(_firm_user(firm, "viewer@test.dev", WorkspaceMember.Role.VIEWER))
        if principal == "outsider":
            return web_client(register_user(email="out@test.dev", password=PASSWORD))
        if principal == "agent":
            return web_client(User.objects.create_user(email="agent@test.dev", is_agent=True))
        return APIClient()

    return make


# Every PAT kind; `node_voice` is minted only by a paired node (its row needs
# the node device), so it is the `node-voice` principal below.
PAT_KINDS = [k for k in PersonalAccessToken.Kind.values if k != PersonalAccessToken.Kind.NODE_VOICE]
MATRIX = [
    ("owner-web", 200),
    *[("owner-pat-" + kind, 401) for kind in PAT_KINDS],
    ("node-secret", 401),
    ("node-voice", 401),
    ("firm-member", 403),
    ("firm-viewer", 403),
    ("outsider", 403),
    ("agent", 403),
    ("anonymous", 401),
]

ENDPOINTS = {
    "voices": lambda c: c.get(VOICES),
    "preferences": lambda c: c.put(
        PREFERENCES, {"language": "tr", "provider": "voice-tts-tr-alt"}, format="json"
    ),
    "preview": lambda c: c.post(PREVIEW, {"language": "tr"}, format="json"),
}


def _changes():
    return (
        VoicePreference.objects.count(),
        AuditLog.objects.filter(action=AUDIT_PREFERENCE_CHANGED).count(),
        ModelUsage.objects.count(),
    )


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, rows, endpoint, principal, expected):
    client = principals(principal)
    before = _changes()
    response = ENDPOINTS[endpoint](client)
    assert response.status_code == expected, getattr(response, "content", b"")[:200]
    if expected != 200:
        assert _changes() == before
    elif endpoint == "preferences":
        assert _changes()[:2] == (before[0] + 1, before[1] + 1)
    elif endpoint == "preview":
        assert response["Content-Type"] == "audio/wav"
        assert _changes()[2] == before[2] + 1


def test_every_pat_kind_is_in_the_matrix():
    covered = {p.removeprefix("owner-pat-") for p, _ in MATRIX if p.startswith("owner-pat-")}
    assert "node-voice" in {p for p, _ in MATRIX}
    assert covered | {PersonalAccessToken.Kind.NODE_VOICE} == set(PersonalAccessToken.Kind.values)


def test_other_methods_are_not_allowed(owner, rows, web_client):
    client = web_client(owner)
    assert client.get(PREFERENCES).status_code == 405
    assert client.post(VOICES, {}, format="json").status_code == 405
    assert client.get(PREVIEW).status_code == 405


# --- scope ---


def test_a_company_workspace_is_refused(owner, firm, rows, web_client):
    client = web_client(owner)
    suffix = f"?workspace={firm.pk}"
    responses = [
        client.get(VOICES + suffix),
        client.put(
            PREFERENCES + suffix,
            {"language": "tr", "provider": "voice-tts-tr-alt"},
            format="json",
        ),
        client.post(PREVIEW + suffix, {"language": "tr"}, format="json"),
    ]
    for response in responses:
        assert response.status_code == 403
        assert response.json()["reason"] == "personal_only"
    assert _changes() == (0, 0, 0)


def test_another_persons_workspace_is_not_found(owner, rows, web_client):
    other = register_user(email="other@test.dev", password=PASSWORD)
    theirs = Workspace.objects.get(owner=other, type=Workspace.Type.PERSONAL)
    client = web_client(owner)
    assert client.get(f"{VOICES}?workspace={theirs.pk}").status_code == 404
    assert client.get(f"{VOICES}?workspace=not-a-uuid").status_code == 404
    response = client.put(
        f"{PREFERENCES}?workspace={theirs.pk}",
        {"language": "tr", "provider": "voice-tts-tr-alt"},
        format="json",
    )
    assert response.status_code == 404
    assert _changes() == (0, 0, 0)


def test_a_preference_never_crosses_a_workspace(owner, workspace, firm, rows, web_client):
    VoicePreference.objects.create(workspace=workspace, language="tr", provider="voice-tts-tr-alt")
    conversation = Conversation.objects.create(workspace=firm, created_by=owner)
    response = web_client(owner).post(
        SPEECH, {"conversation": str(conversation.id), "text": "Merhaba."}, format="json"
    )
    assert response.status_code == 200
    usage = ModelUsage.objects.get(purpose="voice.tts")
    assert usage.provider.name == "fake-tts-local"
    assert "tts_preference" not in usage.context_report


# --- the catalogue ---


def test_the_catalogue_offers_eligible_rows_per_language(owner, workspace, rows, web_client):
    VoicePreference.objects.create(workspace=workspace, language="en", provider="voice-tts-en-alt")
    response = web_client(owner).get(VOICES)
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    body = response.json()
    assert body["workspace"] == str(workspace.pk)
    by_language = {entry["language"]: entry for entry in body["languages"]}
    assert sorted(by_language) == ["en", "tr"]
    tr = by_language["tr"]
    assert [v["provider"] for v in tr["voices"]] == ["fake-tts-local", "voice-tts-tr-alt"]
    assert tr["preference"] is None
    alt = tr["voices"][1]
    assert alt["label"] == "voice-tts-tr-alt-model"
    assert alt["locality"] == "local"
    assert alt["metered"] is False
    assert Decimal(alt["price_per_mchar"]) == 0
    assert alt["voices"] == []
    en = by_language["en"]
    assert [v["provider"] for v in en["voices"]] == ["fake-tts-local", "voice-tts-en-alt"]
    assert en["preference"] == {"provider": "voice-tts-en-alt", "voice": "", "eligible": True}
    # Rows the gateway never selects for audio are never offered.
    offered = {v["provider"] for entry in body["languages"] for v in entry["voices"]}
    assert not offered & {"cloud-tts", "off-tts"}
    # Reads only.
    assert not ModelUsage.objects.exists()


def test_a_stale_preference_is_shown_not_eligible(owner, workspace, rows, web_client):
    VoicePreference.objects.create(workspace=workspace, language="tr", provider="voice-tts-tr-alt")
    rows["tr"].is_active = False
    rows["tr"].save(update_fields=["is_active"])
    tr = next(e for e in web_client(owner).get(VOICES).json()["languages"] if e["language"] == "tr")
    assert tr["preference"]["eligible"] is False


def test_the_cloud_row_offers_its_closed_voice_list(owner, rows, web_client, settings, monkeypatch):
    monkeypatch.setenv("FRIDAY_TEST_OR_KEY", "placeholder-not-a-key")
    settings.OPENROUTER_TTS_VOICES = ["alloy", "nova"]
    ModelProvider.objects.create(
        name="openrouter-tts",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=TTS,
        model_id="openai/gpt-4o-mini-tts",
        api_key_env_var="FRIDAY_TEST_OR_KEY",
        base_url="https://openrouter.example.test/api/v1",
        priority=11,
        personal_data_allowed=True,  # the owner's d2 toggle
        price_per_mchar="12.0",
    )
    tr = next(e for e in web_client(owner).get(VOICES).json()["languages"] if e["language"] == "tr")
    cloud = next(v for v in tr["voices"] if v["provider"] == "openrouter-tts")
    assert cloud["voices"] == ["alloy", "nova"]
    assert cloud["locality"] == "cloud"
    assert cloud["metered"] is True
    client = web_client(owner)
    ok = {"language": "tr", "provider": "openrouter-tts", "voice": "nova"}
    assert client.put(PREFERENCES, ok, format="json").status_code == 200
    bad = {**ok, "voice": "shimmer"}
    response = client.put(PREFERENCES, bad, format="json")
    assert response.status_code == 400 and response.json()["reason"] == "unknown_voice"
    assert VoicePreference.objects.get().voice == "nova"


# --- the preference ---


def _put(client, **body):
    return client.put(PREFERENCES, {"language": "tr", **body}, format="json")


def test_a_change_writes_exactly_one_audit_row(owner, workspace, rows, web_client):
    client = web_client(owner)
    response = _put(client, provider="voice-tts-tr-alt")
    assert response.status_code == 200
    tr = next(e for e in response.json()["languages"] if e["language"] == "tr")
    assert tr["preference"] == {"provider": "voice-tts-tr-alt", "voice": "", "eligible": True}
    saved = VoicePreference.objects.get()
    assert (saved.workspace_id, saved.language, saved.provider) == (
        workspace.pk,
        "tr",
        "voice-tts-tr-alt",
    )
    row = AuditLog.objects.get(action=AUDIT_PREFERENCE_CHANGED)
    assert row.workspace_id == workspace.pk
    assert row.actor_id == owner.pk
    assert row.metadata == {
        "language": "tr",
        "provider": "voice-tts-tr-alt",
        "voice": "",
        "previous_provider": "",
        "previous_voice": "",
    }
    # The same choice again changes nothing and writes nothing.
    assert _put(client, provider="voice-tts-tr-alt").status_code == 200
    assert AuditLog.objects.filter(action=AUDIT_PREFERENCE_CHANGED).count() == 1
    # Switching writes one more; clearing one more and removes the row.
    assert _put(client, provider="fake-tts-local").status_code == 200
    assert _put(client, provider="").status_code == 200
    assert not VoicePreference.objects.exists()
    metadata = list(
        AuditLog.objects.filter(action=AUDIT_PREFERENCE_CHANGED)
        .order_by("created_at")
        .values_list("metadata", flat=True)
    )
    assert [(m["previous_provider"], m["provider"]) for m in metadata] == [
        ("", "voice-tts-tr-alt"),
        ("voice-tts-tr-alt", "fake-tts-local"),
        ("fake-tts-local", ""),
    ]
    # Clearing an unset preference is a no-op.
    assert _put(client, provider="").status_code == 200
    assert AuditLog.objects.filter(action=AUDIT_PREFERENCE_CHANGED).count() == 3


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"provider": "cloud-tts"}, "not_eligible"),  # not personal-data-allowed
        ({"provider": "off-tts"}, "not_eligible"),  # inactive
        ({"provider": "voice-tts-en-alt"}, "not_eligible"),  # speaks another language
        ({"provider": "no-such-row"}, "not_eligible"),
        ({"provider": "voice-tts-tr-alt", "voice": "alloy"}, "unknown_voice"),
        ({"provider": "", "voice": "alloy"}, "unknown_voice"),
        ({"provider": "voice-tts-tr-alt", "language": "de"}, "unknown_language"),
    ],
)
def test_a_preference_can_never_widen_the_set(owner, rows, web_client, body, reason):
    response = web_client(owner).put(PREFERENCES, {"language": "tr", **body}, format="json")
    assert response.status_code == 400
    assert response.json()["reason"] == reason
    assert _changes() == (0, 0, 0)


def test_a_malformed_body_is_a_400(owner, rows, web_client):
    client = web_client(owner)
    assert client.put(PREFERENCES, {}, format="json").status_code == 400
    assert client.put(PREFERENCES, {"language": "x" * 9}, format="json").status_code == 400
    assert _changes() == (0, 0, 0)


def test_the_service_refuses_any_channel_but_the_web(owner, workspace, rows):
    from core.channels import CHANNEL_CLI, CHANNEL_NODE_VOICE, CHANNEL_TELEGRAM
    from core.owner_web import OwnerWebRequired
    from voice.preferences import set_preference

    for channel in (CHANNEL_CLI, CHANNEL_NODE_VOICE, CHANNEL_TELEGRAM):
        with pytest.raises(OwnerWebRequired):
            set_preference(
                actor=owner,
                workspace=workspace,
                channel=channel,
                language="tr",
                provider="voice-tts-tr-alt",
            )
    assert _changes() == (0, 0, 0)


# --- used by a voice turn ---


def _speak(client, conversation, language="tr"):
    return client.post(
        SPEECH,
        {"conversation": str(conversation.id), "text": "Merhaba.", "language": language},
        format="json",
    )


def test_the_preference_is_used_by_synthesize_sentence(
    owner, workspace, conversation, rows, web_client
):
    client = web_client(owner)
    assert _speak(client, conversation).status_code == 200
    assert ModelUsage.objects.get().provider.name == "fake-tts-local"
    VoicePreference.objects.create(workspace=workspace, language="tr", provider="voice-tts-tr-alt")
    assert _speak(client, conversation).status_code == 200
    usage = ModelUsage.objects.latest("created_at")
    assert usage.provider.name == "voice-tts-tr-alt"
    assert usage.routing_reason == "preference:tr"
    assert usage.context_report["tts_preference"] == "voice-tts-tr-alt"
    # Another language keeps its own (unset) choice.
    assert _speak(client, conversation, "en").status_code == 200
    assert ModelUsage.objects.latest("created_at").provider.name == "fake-tts-local"


def test_an_ineligible_preference_falls_back_to_the_route(
    owner, workspace, conversation, rows, web_client
):
    VoicePreference.objects.create(workspace=workspace, language="tr", provider="cloud-tts")
    assert _speak(web_client(owner), conversation).status_code == 200
    usage = ModelUsage.objects.get()
    assert usage.provider.name == "fake-tts-local"
    assert usage.context_report["tts_preference"] == "cloud-tts"


def test_a_conversation_kept_local_is_never_spoken_by_a_cloud_voice(
    owner, workspace, conversation, rows, web_client, monkeypatch
):
    """ADR-028 amendment: a spoken sentence may repeat a file kept from the
    cloud, also when the owner prefers a cloud voice for everything else."""
    ModelProvider.objects.filter(name="cloud-tts").update(
        personal_data_allowed=True, price_per_mchar=1
    )
    for module in ("gateway", "routing"):  # a fake row is local otherwise
        monkeypatch.setattr(
            f"ai_core.{module}.effective_locality",
            lambda provider: "cloud" if provider.name == "cloud-tts" else "local",
        )
    VoicePreference.objects.create(workspace=workspace, language="tr", provider="cloud-tts")
    client = web_client(owner)
    assert _speak(client, conversation).status_code == 200
    assert ModelUsage.objects.get().provider.name == "cloud-tts"
    Conversation.objects.filter(pk=conversation.pk).update(personal_data=True, local_only=True)
    assert _speak(client, conversation).status_code == 200
    assert ModelUsage.objects.latest("created_at").provider.name == "fake-tts-local"


def test_live_node_voice_uses_the_same_preference(owner, workspace, rows):
    VoicePreference.objects.create(workspace=workspace, language="tr", provider="voice-tts-tr-alt")
    _, secret = pair_node(owner)
    client = bearer(mint_token(secret))
    opened = client.post(SESSIONS_URL, {}, format="json")
    assert opened.status_code == 201, opened.content
    conversation = Conversation.objects.get(pk=opened.json()["conversation_id"])
    assert _speak(client, conversation).status_code == 200
    assert ModelUsage.objects.get(purpose="voice.tts").provider.name == "voice-tts-tr-alt"


def test_no_utterance_writes_an_audit_row(owner, workspace, conversation, rows, web_client):
    VoicePreference.objects.create(workspace=workspace, language="tr", provider="voice-tts-tr-alt")
    client = web_client(owner)
    before = AuditLog.objects.count()
    assert _speak(client, conversation).status_code == 200
    from django.core.files.uploadedfile import SimpleUploadedFile

    upload = client.post(
        TRANSCRIPTIONS,
        {
            "conversation": str(conversation.id),
            "audio": SimpleUploadedFile("u.wav", make_wav(), content_type="audio/wav"),
        },
        format="multipart",
    )
    assert upload.status_code == 200
    assert AuditLog.objects.count() == before


# --- the preview ---


def test_the_preview_speaks_the_fixed_sentence_through_the_pinned_row(
    owner, workspace, rows, web_client
):
    response = web_client(owner).post(
        PREVIEW, {"language": "tr", "provider": "voice-tts-tr-alt"}, format="json"
    )
    assert response.status_code == 200
    assert response["Content-Type"] == "audio/wav"
    assert response["Cache-Control"] == "no-store"
    assert response.content[:4] == b"RIFF"
    usage = ModelUsage.objects.get()
    assert usage.purpose == "voice.tts"
    assert usage.workspace_id == workspace.pk
    assert usage.provider.name == "voice-tts-tr-alt"
    assert usage.routing_reason == "pinned"
    assert usage.context_report["voice_preview"] is True
    fixed = django_settings.VOICE_PREVIEW_TEXTS["tr"]
    assert usage.context_report["input_bytes"] == len(fixed.encode("utf-8"))
    # Previewing never changes the choice.
    assert not VoicePreference.objects.exists()
    assert not AuditLog.objects.filter(action=AUDIT_PREFERENCE_CHANGED).exists()


def test_the_preview_without_a_row_uses_the_current_choice(owner, workspace, rows, web_client):
    VoicePreference.objects.create(workspace=workspace, language="en", provider="voice-tts-en-alt")
    response = web_client(owner).post(PREVIEW, {"language": "en"}, format="json")
    assert response.status_code == 200
    assert ModelUsage.objects.get().routing_reason == "preference:en"


def test_the_preview_ignores_client_text(owner, rows, web_client):
    response = web_client(owner).post(
        PREVIEW, {"language": "tr", "text": "CANARY owner text"}, format="json"
    )
    assert response.status_code == 200
    fixed = django_settings.VOICE_PREVIEW_TEXTS["tr"]
    assert ModelUsage.objects.get().context_report["input_bytes"] == len(fixed.encode("utf-8"))


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"provider": "cloud-tts"}, "not_eligible"),
        ({"provider": "voice-tts-en-alt"}, "not_eligible"),
        ({"language": "de"}, "unknown_language"),
    ],
)
def test_the_preview_refuses_a_row_outside_the_catalogue(owner, rows, web_client, body, reason):
    response = web_client(owner).post(PREVIEW, {"language": "tr", **body}, format="json")
    assert response.status_code == 400
    assert response.json()["reason"] == reason
    assert not ModelUsage.objects.exists()


def test_the_preview_refuses_a_voice_without_a_provider(owner, rows, web_client):
    """The `set_preference` rule: a voice id is one row's, so a bare
    `voice` is `unknown_voice` -- refused before any gateway call."""
    response = web_client(owner).post(PREVIEW, {"language": "tr", "voice": "alloy"}, format="json")
    assert response.status_code == 400
    assert response.json()["reason"] == "unknown_voice"
    assert not ModelUsage.objects.exists()


def test_the_preview_is_budgeted(owner, rows, web_client):
    AIBudget.objects.create(
        name="audio", purposes=["voice.tts"], monthly_limit_usd="0.000000", is_active=True
    )
    rows["tr"].price_per_mchar = "1000"
    rows["tr"].save(update_fields=["price_per_mchar"])
    response = web_client(owner).post(
        PREVIEW, {"language": "tr", "provider": "voice-tts-tr-alt"}, format="json"
    )
    assert response.status_code == 429
    assert response.json()["code"] == "voice.budget_exceeded"


def test_the_preview_is_throttled(owner, rows, web_client, monkeypatch):
    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"voice_preview": "2/min"})
    client = web_client(owner)
    statuses = [
        client.post(PREVIEW, {"language": "tr"}, format="json").status_code for _ in range(3)
    ]
    assert statuses == [200, 200, 429]


def test_default_voice_settings_rates():
    rates = django_settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    assert rates["voice_preview"] == "10/min"
    assert rates["voice_settings"] == "60/min"


def test_voice_uses_the_ai_core_catalogue_helpers():
    """One copy of each rule: `voice` re-uses `ai_core.voices`, which `ops`
    preflight imports too (`ops` may not import `voice`)."""
    from ai_core import voices
    from voice import preferences, services

    assert preferences.languages is voices.languages
    assert preferences.voice_ids_for is voices.voice_ids_for
    assert services.voice_ids_for is voices.voice_ids_for

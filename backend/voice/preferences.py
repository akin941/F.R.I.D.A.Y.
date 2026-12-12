"""The voice catalogue and the owner's voice choice (Phase 19 D8, ADR-023).

- `languages()` (from `ai_core.voices`, shared with preflight): the
  languages a voice can be chosen for -- the TTS route languages plus the
  STT language (the set `/voice/speech` accepts).
- `catalogue(workspace)`: per language, the TTS rows the gateway could use
  for `voice.tts` right now (`InferenceGateway.eligible_providers`: L1 --
  audio is always personal data --, L3, the chain), filtered to the rows
  that speak that language (`ModelProvider.tts_language`, "" = any), with a
  label, locality, price, the voice ids on offer and the workspace's
  current preference. Reads only.
- `set_preference(...)`: the owner, over the web, in their PERSONAL
  workspace, picks one of those rows (and, for a row with a closed voice
  list, one of its voice ids) -- or clears the choice. A change writes one
  `voice.preference_changed` audit row (language, row name, voice id; never
  audio or text); a no-op writes nothing. A spoken utterance, a channel, a
  PAT or a tool can never reach it (ADR-015): the only caller is the
  web-only view, and `require_owner_web` checks again here.
- `preference_for(workspace, language)`: what `synthesize_sentence` passes
  to the gateway as `preference` -- the row name and voice id, the voice id
  dropped when it is no longer on that row's closed list. The gateway
  still admits the row only if it is eligible at the call (a preference
  never widens the set; L2 keeps a local preferred voice local).
- `preview(...)`: one fixed sentence per language (`VOICE_PREVIEW_TEXTS`,
  never owner text) spoken by a catalogue row, pinned (`only_provider`) --
  `voice.tts` purpose and budget, a ModelUsage row like any speech call.

Preferences live in a workspace and never cross one: a company
workspace's conversation never uses the personal workspace's choice.
"""

from decimal import Decimal

from django.conf import settings
from django.db import transaction

from ai_core import metering
from ai_core.audio import InvalidAudio, normalize_tts_wav
from ai_core.exceptions import GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider
from ai_core.voices import label_for, languages, voice_ids_for
from audit.services import record_audit
from core.owner_web import require_owner_web
from voice.models import VoicePreference
from voice.services import (
    PURPOSE_TTS,
    TextToSpeechFailed,
    map_gateway_error,
    preference_for,
)

AUDIT_PREFERENCE_CHANGED = "voice.preference_changed"


class PreferenceRefused(Exception):
    """A refused preference change or preview. `reason` is a closed token:
    `unknown_language`, `not_eligible`, `unknown_voice` (400) or
    `personal_only` (403)."""

    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


def _eligible_rows():
    return InferenceGateway().eligible_providers(
        purpose=PURPOSE_TTS, capability=ModelProvider.Capability.TTS
    )


def _speaks(row, language):
    return not row.tts_language or row.tts_language == language


def _row_payload(row, route_provider):
    return {
        "provider": row.name,
        "label": label_for(row.model_id) or row.name,
        "model_id": row.model_id,
        "language": row.tts_language,
        "locality": row._effective_locality,
        "metered": metering.is_metered(row),
        "price_per_mchar": str(row.price_per_mchar or Decimal("0")),
        "voices": voice_ids_for(row.name),
        "routed": row.name == route_provider,
    }


def catalogue(workspace):
    rows = _eligible_rows()
    routes = getattr(settings, "VOICE_TTS_ROUTES", None) or {}
    saved = {p.language: p for p in VoicePreference.objects.filter(workspace=workspace)}
    result = []
    for language in languages():
        route_provider = (routes.get(language) or {}).get("provider") or ""
        offered = [row for row in rows if _speaks(row, language)]
        names = {row.name for row in offered}
        preference = saved.get(language)
        result.append(
            {
                "language": language,
                "route": route_provider,
                "preference": (
                    {
                        "provider": preference.provider,
                        "voice": preference.voice,
                        # A row turned off (or a voice id dropped from the
                        # list) since the choice: the route serves meanwhile.
                        "eligible": preference.provider in names
                        and (
                            not preference.voice
                            or preference.voice in voice_ids_for(preference.provider)
                        ),
                    }
                    if preference
                    else None
                ),
                "voices": [_row_payload(row, route_provider) for row in offered],
            }
        )
    return result


def _check_choice(language, provider, voice):
    if language not in languages():
        raise PreferenceRefused("unknown_language", "Unsupported language.")
    row = next(
        (r for r in _eligible_rows() if r.name == provider and _speaks(r, language)),
        None,
    )
    if row is None:
        raise PreferenceRefused("not_eligible", "That voice is not available for this language.")
    if voice and voice not in voice_ids_for(provider):
        raise PreferenceRefused("unknown_voice", "That voice id is not offered by this row.")
    return row


def _require_personal(workspace):
    if workspace.type != workspace.Type.PERSONAL:
        raise PreferenceRefused("personal_only", "Voice choices live in the personal workspace.")


def set_preference(*, actor, workspace, channel, language, provider, voice=""):
    """Set (or, with an empty `provider`, clear) the workspace's voice for
    `language`. Returns the saved `VoicePreference` or None (cleared).
    Raises `OwnerWebRequired` / `PreferenceRefused`."""
    require_owner_web(actor=actor, workspace=workspace, channel=channel)
    _require_personal(workspace)
    provider = str(provider or "")
    voice = str(voice or "")
    if language not in languages():
        raise PreferenceRefused("unknown_language", "Unsupported language.")
    if provider:
        _check_choice(language, provider, voice)
    elif voice:
        raise PreferenceRefused("unknown_voice", "A voice id needs a provider row.")
    with transaction.atomic():
        current = (
            VoicePreference.objects.select_for_update()
            .filter(workspace=workspace, language=language)
            .first()
        )
        before = (current.provider, current.voice) if current else ("", "")
        if before == (provider, voice):
            return current
        if not provider:
            current.delete()
            saved = None
        elif current is None:
            saved = VoicePreference.objects.create(
                workspace=workspace, language=language, provider=provider, voice=voice
            )
        else:
            current.provider, current.voice = provider, voice
            current.save(update_fields=["provider", "voice", "updated_at"])
            saved = current
        record_audit(
            action=AUDIT_PREFERENCE_CHANGED,
            actor=actor,
            workspace=workspace,
            resource=saved,
            metadata={
                "language": language,
                "provider": provider,
                "voice": voice,
                "previous_provider": before[0],
                "previous_voice": before[1],
            },
        )
    return saved


def preview(*, actor, workspace, channel, language, provider="", voice=""):
    """One fixed sentence in `language`, spoken by `provider` (a catalogue
    row, pinned) or, without one, by what a voice turn would use now
    (preference, then route). Returns checked WAV bytes. Raises
    `OwnerWebRequired`, `PreferenceRefused` or a `VoiceServiceError`."""
    require_owner_web(actor=actor, workspace=workspace, channel=channel)
    _require_personal(workspace)
    texts = getattr(settings, "VOICE_PREVIEW_TEXTS", None) or {}
    if language not in languages() or not texts.get(language):
        raise PreferenceRefused("unknown_language", "Unsupported language.")
    provider = str(provider or "")
    voice = str(voice or "")
    if provider:
        _check_choice(language, provider, voice)
        preference = {"provider": provider, "voice": voice}
    elif voice:
        # The `set_preference` rule: a voice id is only ever one row's.
        raise PreferenceRefused("unknown_voice", "A voice id needs a provider row.")
    else:
        preference = preference_for(workspace, language)
    try:
        result = InferenceGateway().synthesize(
            "voice.tts",  # a literal: the purpose-coverage scan reads it
            texts[language],
            params={"language": language},
            actor=actor,
            workspace=workspace,
            context_report={"voice_preview": True},
            budget_session=f"voice-preview:{workspace.pk}",
            only_provider=provider or None,
            preference=preference,
        )
    except GatewayError as exc:
        raise map_gateway_error(exc, TextToSpeechFailed) from exc
    try:
        wav, _info = normalize_tts_wav(result.audio, max_seconds=settings.VOICE_TTS_MAX_SECONDS)
    except InvalidAudio as exc:
        raise TextToSpeechFailed(
            f"Speech synthesis returned invalid audio ({exc.reason})."
        ) from exc
    return wav

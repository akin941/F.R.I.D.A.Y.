"""Voice transport services (Phase 6 branch 2, ADR-011, brief D1-D5/D9, A3/A5).

Two edges around the unchanged chat turn:

- `transcribe_utterance`: a validated 16 kHz mono PCM16 WAV (bytes held in
  request memory only) -> one `voice.stt` gateway call -> the transcript,
  returned to the caller and nothing else. The transcript is never written
  to a row or a log by this app: the client sends it on through the
  ordinary messages endpoint, where it is a user message like typed text.
- `synthesize_sentence`: one reply sentence -> one `voice.tts` gateway call
  -> a checked `audio/wav`.

Every call goes through `ai_core`'s InferenceGateway (ADR-003): one
`ModelUsage` row each, workspace = the conversation's, `context_report`
carrying `input_mode` and the turn's trace id -- never audio, never text.
Audio calls are always personal data in the gateway itself (D5).

The per-session budget window (A3) is keyed on a SERVER-held value -- the
conversation id -- never on a request field, so a client cannot dodge the
session cap by sending a fresh session value per call (branch-1 review
follow-up).
"""

import logging
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from ai_core.audio import InvalidAudio, normalize_tts_wav, parse_stt_input
from ai_core.exceptions import BudgetExceeded, GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelUsage
from ai_core.routing import CLOUD, LOCAL, effective_locality
from assistant.models import Message
from core.tracing import TRACE_REPORT_KEY, trace_report
from voice.models import (
    CLIENT_STAGES,
    MAX_STAGE_MS,
    SOURCE_WEB,
    SOURCES,
    VoicePreference,
    VoiceTurnTrace,
)

logger = logging.getLogger(__name__)

PURPOSE_STT = "voice.stt"
PURPOSE_TTS = "voice.tts"
WAV_CONTENT_TYPE = "audio/wav"
# WAV header allowance on top of the PCM payload when sizing the upload cap
# (a canonical header is 44 bytes; leave room for a small LIST chunk).
_WAV_HEADER_ALLOWANCE = 1024
# Multipart framing (boundaries, part headers, the `conversation` field) on
# top of the file itself, for the pre-parse Content-Length check.
_MULTIPART_ALLOWANCE = 8 * 1024
# Phase 19 D8: the seeded cloud TTS row whose voice ids are a closed settings
# list (`OPENROUTER_TTS_VOICES`); every other row speaks one voice (speaches
# picks the Piper voice by model id), so its only voice id is "" (its own).
OPENROUTER_TTS_ROW = "openrouter-tts"


class VoiceServiceError(Exception):
    """A voice request refused with a stable `code` (core/error_codes.py)
    and HTTP `status`. Messages are content-free: never audio, never text."""

    code = "voice.error"
    status = 400
    default_message = "Voice request failed."

    def __init__(self, message=""):
        super().__init__(message or self.default_message)


class UnsupportedAudio(VoiceServiceError):
    code = "voice.unsupported_audio"
    status = 415
    default_message = "Audio must be a 16 kHz mono 16-bit PCM WAV."


class UploadTooLarge(VoiceServiceError):
    code = "voice.upload_too_large"
    status = 413
    default_message = "Utterance exceeds the maximum length."


class NoLocalProvider(VoiceServiceError):
    code = "voice.no_local_provider"
    status = 503
    default_message = "No speech provider allowed to process personal data is available."


class SpeechToTextFailed(VoiceServiceError):
    code = "voice.stt_failed"
    status = 502
    default_message = "Transcription failed."


class TextToSpeechFailed(VoiceServiceError):
    code = "voice.tts_failed"
    status = 502
    default_message = "Speech synthesis failed."


class VoiceBudgetExceeded(VoiceServiceError):
    code = "voice.budget_exceeded"
    status = 429
    default_message = "The audio budget is exhausted."


def max_upload_bytes():
    """The utterance cap in bytes (D2/D3): `VOICE_MAX_UTTERANCE_SECONDS` of
    16 kHz mono PCM16 plus a header allowance -- 30 s = 960 KB, below
    Django's 2.5 MB in-memory threshold."""
    return settings.VOICE_MAX_UTTERANCE_SECONDS * 16_000 * 2 + _WAV_HEADER_ALLOWANCE


def max_request_bytes():
    """The whole multipart request's cap (pre-parse Content-Length check)."""
    return max_upload_bytes() + _MULTIPART_ALLOWANCE


def budget_session_for(conversation):
    """The A3 per-session budget key: server-held, derived from the
    conversation, never from the request."""
    return f"voice:{conversation.pk}"


def _report(trace_id):
    return {"input_mode": Message.InputMode.VOICE, **trace_report(trace_id)}


def map_gateway_error(exc, failure_cls):
    if isinstance(exc, BudgetExceeded):
        return VoiceBudgetExceeded()
    if isinstance(exc, NoProviderAvailable):
        return NoLocalProvider()
    return failure_cls(f"{failure_cls.default_message} ({exc.error_type})")


def transcribe_utterance(*, conversation, actor, audio, trace_id="", source=SOURCE_WEB):
    """D1/D2/D3: validate `audio` and transcribe it in the request thread.
    Returns `{"text", "audio_seconds", "language"}`. Raises a
    `VoiceServiceError` -- before any model call for bad audio."""
    try:
        info = parse_stt_input(audio, max_seconds=settings.VOICE_MAX_UTTERANCE_SECONDS)
    except InvalidAudio as exc:
        if exc.reason == "too_long":
            raise UploadTooLarge() from exc
        raise UnsupportedAudio() from exc
    try:
        result = InferenceGateway().transcribe(
            PURPOSE_STT,
            bytes(audio),
            content_type=WAV_CONTENT_TYPE,
            params={"language": settings.VOICE_STT_LANGUAGE},
            actor=actor,
            workspace=conversation.workspace,
            context_report=_report(trace_id),
            budget_session=budget_session_for(conversation),
        )
    except GatewayError as exc:
        raise map_gateway_error(exc, SpeechToTextFailed) from exc
    if trace_id:
        record_trace(
            conversation=conversation,
            trace_id=trace_id,
            server_timings={"stt_ms": result.usage.latency_ms},
            source=source,
        )
    return {
        "text": result.text,
        # The duration of audio that really arrived (D3), not the server's.
        "audio_seconds": round(info.seconds, 3),
        "language": result.language or "",
    }


def voice_ids_for(provider_name):
    """Phase 19 D8: the closed voice-id list of a TTS row ([] = the row's
    one voice, "")."""
    if provider_name == OPENROUTER_TTS_ROW:
        return list(getattr(settings, "OPENROUTER_TTS_VOICES", None) or ())
    return []


def preference_for(workspace, language):
    """Phase 19 D8: the gateway `preference` for this workspace and
    language (`{"provider", "voice"}`), or None. Read from the
    conversation's own workspace only -- a preference never crosses a
    workspace. A voice id no longer on the row's closed list is dropped
    (the row's default voice). Eligibility is the gateway's call."""
    if workspace is None or not language:
        return None
    row = VoicePreference.objects.filter(workspace=workspace, language=language).first()
    if row is None:
        return None
    voice = row.voice if row.voice in voice_ids_for(row.provider) else ""
    return {"provider": row.provider, "voice": voice}


def synthesize_sentence(
    *, conversation, actor, text, language="", trace_id="", timings=None, source=SOURCE_WEB
):
    """D1/D7/A2: one reply sentence -> checked WAV bytes. `language` picks
    the TTS route (provider chosen by the gateway among allowed rows, never
    by the client). Phase 19 D8: the workspace's voice preference for that
    language, if any, is passed as the gateway's `preference` (web and live
    node voice alike); unset = the route, as before. `timings` are the
    client's stage timings for the trace (A5), reported with the turn's
    last speech request."""
    language = language or settings.VOICE_STT_LANGUAGE
    try:
        result = InferenceGateway().synthesize(
            PURPOSE_TTS,
            text,
            params={"language": language},
            actor=actor,
            workspace=conversation.workspace,
            context_report=_report(trace_id),
            budget_session=budget_session_for(conversation),
            preference=preference_for(conversation.workspace, language),
        )
    except GatewayError as exc:
        raise map_gateway_error(exc, TextToSpeechFailed) from exc
    try:
        wav, _info = normalize_tts_wav(result.audio, max_seconds=settings.VOICE_TTS_MAX_SECONDS)
    except InvalidAudio as exc:
        raise TextToSpeechFailed(
            f"Speech synthesis returned invalid audio ({exc.reason})."
        ) from exc
    if trace_id:
        record_trace(
            conversation=conversation,
            trace_id=trace_id,
            server_timings={"tts_first_ms": result.usage.latency_ms},
            client_timings=timings,
            source=source,
        )
    return wav


def _clean_timings(timings, allowed):
    cleaned = {}
    for key, value in (timings or {}).items():
        if key not in allowed or isinstance(value, bool) or not isinstance(value, int):
            continue
        if 0 <= value <= MAX_STAGE_MS:
            cleaned[key] = value
    return cleaned


def record_trace(
    *, conversation, trace_id, server_timings=None, client_timings=None, source=SOURCE_WEB
):
    """Upsert the turn's `VoiceTurnTrace` (A5): timings only. A server
    stage is written once (the first STT/TTS call of the turn); client
    stages are overwritten by the latest report. A trace id already used
    by another conversation of the workspace is left alone (correlation
    id, never a key into someone else's row). Never raises: a trace is
    observability, it must not fail the voice request.

    `source` (Phase 11 D14) is the server's reading of the request channel
    (`web` | `node`), written when the row is created; a `source` key in the
    client's timings is never read (it is not a stage)."""
    if source not in dict(SOURCES):
        source = SOURCE_WEB
    server = _clean_timings(server_timings, {"stt_ms", "tts_first_ms"})
    client = _clean_timings(client_timings, set(CLIENT_STAGES))
    if not server and not client:
        return None
    try:
        with transaction.atomic():
            trace, _created = VoiceTurnTrace.objects.select_for_update().get_or_create(
                workspace=conversation.workspace,
                trace_id=trace_id,
                defaults={"conversation": conversation, "source": source},
            )
            if trace.conversation_id != conversation.pk:
                return None
            changed = []
            for key, value in server.items():
                if getattr(trace, key) is None:
                    setattr(trace, key, value)
                    changed.append(key)
            for key, value in client.items():
                setattr(trace, key, value)
                changed.append(key)
            if changed:
                trace.save(update_fields=[*changed, "updated_at"])
            return trace
    except IntegrityError:
        logger.warning("voice trace upsert raced; timings dropped")
        return None


# A turn has a handful of calls (router, chat, STT, a few TTS sentences); a
# trace id that matches more rows than this is not one turn.
_RECEIPT_MAX_ROWS = 200


def _money(value):
    return str((value or Decimal("0")).quantize(Decimal("0.000001")))


def _reached_cloud(row):
    """Phase 19 D3: did this attempt row (final or not) reach a cloud
    provider? Locality, not cost: the locality recorded on the row at the
    call, else (rows before Phase 19) the provider's locality now. A row
    with no provider reached nothing."""
    if row.provider is None:
        return False
    recorded = (row.context_report or {}).get("locality")
    if recorded in (LOCAL, CLOUD):
        return recorded == CLOUD
    return effective_locality(row.provider) == CLOUD


def usage_receipt(*, conversation, trace_id=""):
    """The "bu ne kadar tuttu?" voice route (Phase 6 A7): a READ of the
    `ModelUsage` rows already written -- the cost of the turn that carried
    `trace_id` (every gateway call of a spoken turn records it, A5) plus
    today's total in the conversation's workspace. Numbers only: purposes,
    counts, tokens, audio seconds and the estimated cost; never a prompt,
    transcript or reply. The conversation was resolved through
    `for_actor()`, so the workspace is one the actor can reach.

    Phase 19 D2 (one `ModelUsage` row per provider attempt): calls, failed
    calls and the per-purpose counts count FINAL rows (one per gateway
    call); tokens and cost sum every row (a failed attempt's cost is real
    spend); `audio_seconds` is read from final rows only, so an audio
    fallback never doubles the seconds. `local_only` is locality: no
    attempt row of the turn reached a cloud provider."""
    workspace_rows = ModelUsage.objects.filter(workspace=conversation.workspace)
    turn = None
    if trace_id:
        rows = list(
            workspace_rows.filter(**{f"context_report__{TRACE_REPORT_KEY}": trace_id})
            .select_related("provider")
            .order_by("created_at")[:_RECEIPT_MAX_ROWS]
        )
        if rows:
            final_rows = [row for row in rows if row.is_final]
            purposes = {}
            for row in final_rows:
                purposes[row.purpose] = purposes.get(row.purpose, 0) + 1
            audio_seconds = 0.0
            for row in final_rows:
                value = (row.context_report or {}).get("audio_seconds", 0)
                if isinstance(value, int | float) and not isinstance(value, bool):
                    audio_seconds += float(value)
            turn = {
                "trace_id": trace_id,
                "calls": len(final_rows),
                "failed_calls": sum(1 for row in final_rows if not row.success),
                "input_tokens": sum(row.input_tokens for row in rows),
                "output_tokens": sum(row.output_tokens for row in rows),
                "audio_seconds": round(audio_seconds, 3),
                "estimated_cost": _money(sum((row.estimated_cost for row in rows), Decimal("0"))),
                "local_only": not any(_reached_cloud(row) for row in rows),
                "purposes": purposes,
            }
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    today = workspace_rows.filter(created_at__gte=start).aggregate(
        calls=Count("id", filter=Q(is_final=True)),
        input_tokens=Sum("input_tokens"),
        output_tokens=Sum("output_tokens"),
        cost=Sum("estimated_cost"),
    )
    return {
        "turn": turn,
        "today": {
            "calls": today["calls"] or 0,
            "input_tokens": today["input_tokens"] or 0,
            "output_tokens": today["output_tokens"] or 0,
            "estimated_cost": _money(today["cost"]),
        },
        "currency": "USD",
    }

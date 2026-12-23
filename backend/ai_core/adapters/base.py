"""Adapter contract for LLM providers.

Adapters translate between the gateway's provider-agnostic interface and each
SDK. They never write ModelUsage (the gateway owns accounting) and never let
secrets leak into exception messages.
"""

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime

from ai_core.pools import slot_env_name


@dataclass
class AdapterResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str = ""
    raw_usage: dict = field(default_factory=dict)
    usage_estimated: bool = False
    # Phase 19 D3: a provider-reported cost (OpenRouter `usage.cost`) and the
    # generation id its lookup takes, the audio results' pattern; None / ""
    # when the response carried none (the gateway then prices the row from
    # configuration, `cost_source="configured_price"`).
    reported_cost: Decimal | None = None
    generation_id: str = ""
    # Phase 23 D1: the host behind OpenRouter that answered, cleaned
    # (`ai_core.upstreams.reported_upstream`); "" when not reported.
    upstream: str = ""


@dataclass
class EmbedAdapterResult:
    vectors: list
    input_tokens: int = 0
    # Embeddings have no output tokens; kept so the gateway's shared
    # accounting code (`_record`) can read it uniformly across both result
    # types.
    output_tokens: int = 0
    raw_usage: dict = field(default_factory=dict)
    usage_estimated: bool = False
    reported_cost: Decimal | None = None
    generation_id: str = ""
    upstream: str = ""  # see AdapterResult


@dataclass
class TranscribeAdapterResult:
    """Speech-to-text result (MVP 12). `text` is the transcript.

    STT is priced by audio duration, not tokens, so `audio_seconds` is the
    real cost signal — the gateway records it in `context_report`. The
    token fields exist only so the gateway's shared `_record()` accounting
    reads uniformly across every result type; for STT `input_tokens` stays 0
    (audio in, not text) and `output_tokens` is a best-effort estimate of
    the transcript, never a billed quantity.
    """

    text: str
    audio_seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    raw_usage: dict = field(default_factory=dict)
    usage_estimated: bool = False
    # Phase 6 A3: the provider-reported cost in USD when the response
    # carries one (OpenRouter `usage.cost`), else None -> the gateway falls
    # back to the provider row's configured audio price. `generation_id`
    # (OpenRouter `X-Generation-Id` / response `id`) lets a later Celery
    # task correct that estimate from the provider's generation lookup.
    reported_cost: Decimal | None = None
    generation_id: str = ""
    language: str = ""


@dataclass
class SynthesizeAdapterResult:
    """Text-to-speech result (MVP 12). `audio` is the synthesized bytes and
    `content_type` its MIME type (e.g. "audio/wav").

    TTS is priced by input characters/duration, not output tokens. As with
    STT, the token fields are only for `_record()` uniformity: `input_tokens`
    is a best-effort estimate of the source text, `output_tokens` stays 0
    (audio out, not text).
    """

    audio: bytes
    content_type: str = "audio/wav"
    audio_seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    raw_usage: dict = field(default_factory=dict)
    usage_estimated: bool = False
    reported_cost: Decimal | None = None  # see TranscribeAdapterResult
    generation_id: str = ""


@dataclass
class ImageAdapterResult:
    """Image generation result (Phase 19 D7). `images` are the raw bytes the
    provider returned (n = 1 in v1) and `content_type` the type the
    provider declared (informational only: the gateway checks every image's
    signature, `ai_core.images.inspect`, and records the type it finds).
    Images are priced per image; the token fields exist for `_record()`
    uniformity (a provider may report image tokens).

    `refusal` (a closed reason code, "" = none): the provider ANSWERED --
    a 200, so the call was billed -- but the adapter refused what came back
    (a URL-only answer, invalid base64, a response or image over the size
    cap). `images` is then empty; the gateway records the attempt as the
    call's final `invalid_output` row with its cost kept (the reported cost
    when the response carried one, else the configured price) and never
    falls back -- the same rule as an image that fails `ai_core.images`."""

    images: list
    content_type: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    raw_usage: dict = field(default_factory=dict)
    usage_estimated: bool = False
    reported_cost: Decimal | None = None
    generation_id: str = ""
    refusal: str = ""


class AdapterError(Exception):
    """Provider failure with a secret-safe classification.

    `safe_message` must never contain API keys or raw provider payloads.

    `reason` (Phase 23) is one of `ai_core.exceptions.REASONS` or "": what the
    owner can do about it, where the error type alone does not say. `billed` is
    an `AdapterResult` for an answer that was paid for and is no use, so that
    its attempt row keeps the tokens and the cost."""

    def __init__(
        self, error_type, *, retryable, safe_message="", retry_after=None, reason="", billed=None
    ):
        self.error_type = error_type
        self.retryable = retryable
        self.reason = reason
        self.billed = billed
        # Phase 19 D6: seconds the provider asked us to wait (a 429's
        # `Retry-After`), parsed by the adapter; None when absent/unreadable.
        self.retry_after = retry_after
        super().__init__(safe_message or error_type)


def parse_retry_after(headers, *, now=None):
    """Phase 19 D6: seconds to wait from a 429 response's headers, or None.
    Reads `retry-after-ms` (milliseconds, sent by some OpenAI-compatible
    servers) first, then `retry-after` -- delta-seconds or an HTTP-date
    (RFC 9110 §10.2.3). Negative, non-finite or unparsable values -> None.
    The gateway caps the result (`ai_core.pools.RETRY_AFTER_CAP_SECONDS`)."""
    if headers is None:
        return None
    try:
        millis = headers.get("retry-after-ms")
        value = headers.get("retry-after")
    except Exception:  # noqa: BLE001 -- tolerant: no header object, no wait
        return None
    if millis not in (None, ""):
        try:
            seconds = float(str(millis).strip()) / 1000
        except ValueError:
            seconds = None
        if seconds is not None and seconds == seconds and 0 <= seconds < float("inf"):
            return seconds
    if value in (None, ""):
        return None
    text = str(value).strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
        return max(0.0, seconds)
    if seconds != seconds or seconds < 0 or seconds == float("inf"):
        return None
    return seconds


def with_image_parts(messages, parts):
    """Phase 7b D5: a copy of `messages` whose LAST user message carries
    `parts` (the provider's image blocks) BEFORE its text block; every
    other message -- earlier user turns included -- is the caller's own
    object, untouched. The gateway checks there is such a message with
    text content; an adapter refuses (no request) if not."""
    messages = list(messages)
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") != "user":
            continue
        text = message.get("content", "")
        if not isinstance(text, str):
            break
        messages[index] = {**message, "content": [*parts, {"type": "text", "text": text}]}
        return messages
    raise AdapterError(
        "invalid_request",
        retryable=False,
        safe_message="image input needs a final user message with text",
    )


def retry_after_of(exc):
    """`parse_retry_after` of an SDK exception's HTTP response, if any."""
    response = getattr(exc, "response", None)
    return parse_retry_after(getattr(response, "headers", None))


class BaseAdapter:
    def __init__(self, provider, *, connect_timeout=10, read_timeout=60, key_slot=0):
        self.provider = provider
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        # Phase 19 D6: which pool slot's env var this adapter reads (an
        # index; slot 0 = the row's `api_key_env_var`, as before).
        self.key_slot = key_slot

    def _api_key(self):
        name = (
            (self.provider.api_key_env_var or "")
            if not self.key_slot
            else slot_env_name(self.provider, self.key_slot)
        )
        key = os.environ.get(name or "", "") if name else ""
        if not key:
            # Names only, never a value (the slot's env var is unset).
            label = repr(name) if name else f"for key slot {self.key_slot}"
            raise AdapterError(
                "auth_error",
                retryable=False,
                safe_message=f"env var {label} is not set",
            )
        return key

    def effective_max_output_tokens(self, params):
        """Phase 19 D4: the output-token cap THIS adapter's request will carry
        for `params` -- the worst case a budget reservation prices -- or None
        when the request carries no cap (the worst case is unknown). Reads
        only; never changes `params` or the request."""
        return None

    def complete(self, messages, params, *, purpose="", images=()):
        """Return an AdapterResult.

        `purpose` mirrors the gateway call's `purpose` (e.g. "chat",
        "memory.extraction"). Real provider adapters ignore it — a purpose
        does not change how a request is sent to the provider; the fake
        adapter branches on it to return purpose-appropriate deterministic
        fixtures for tests.

        `images` (Phase 7b D5): `ai_core.vision.ImageAttachment`s, already
        checked by the gateway, placed on the LAST user message before its
        text. The gateway passes `images=` only when there are some, so an
        adapter (or a test double) without the keyword keeps working for
        every text-only call.
        """
        raise NotImplementedError

    def stream(self, messages, params, *, purpose=""):
        """Generator yielding text chunks; returns the final AdapterResult."""
        raise NotImplementedError

    def embed(self, texts, *, purpose=""):
        """Return an EmbedAdapterResult. Providers with no embeddings
        endpoint (e.g. Anthropic) inherit this default."""
        raise AdapterError(
            "not_supported", retryable=False, safe_message="provider does not support embeddings"
        )

    def transcribe(self, audio, *, content_type="", params=None, purpose=""):
        """Return a TranscribeAdapterResult (speech-to-text). `audio` is raw
        bytes; `params` may carry `language` (ISO 639-1 hint, Phase 6 D4).
        Providers with no STT endpoint inherit this default (MVP 12)."""
        raise AdapterError(
            "not_supported", retryable=False, safe_message="provider does not support transcription"
        )

    def synthesize(self, text, *, params=None, purpose=""):
        """Return a SynthesizeAdapterResult (text-to-speech). Providers with
        no TTS endpoint inherit this default (MVP 12)."""
        raise AdapterError(
            "not_supported", retryable=False, safe_message="provider does not support synthesis"
        )

    def generate_image(self, prompt, *, params=None, purpose="", reference_image=None):
        """Return an ImageAdapterResult (Phase 19 D7). `params` carries
        `size` (one of `IMAGE_SIZES`) and `n` (1 in v1). Providers with
        no image endpoint inherit this default. `reference_image` (Phase 7b
        D6): one `ai_core.vision.ImageAttachment`, passed by the gateway only
        when the caller set one."""
        raise AdapterError(
            "not_supported", retryable=False, safe_message="provider does not support images"
        )

    def generation_cost(self, generation_id):
        """The provider's own final cost (USD, Decimal) of one earlier call,
        or None when not (yet) known. Only providers with a generation-lookup
        API (OpenRouter) implement it (Phase 6 A1/A3)."""
        return None

    @staticmethod
    def estimate_tokens(text):
        """Crude fallback when the provider reports no usage (~4 chars/token)."""
        return max(1, len(text) // 4)

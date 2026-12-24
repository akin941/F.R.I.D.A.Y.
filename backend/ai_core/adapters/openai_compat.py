"""OpenAI-compatible adapter (OpenAI, DeepSeek, Ollama, OpenRouter, and the
local speech server -- speaches or the `deploy/voice/` sidecar, Phase 6 D4).

Every chat and embedding request to OpenRouter carries the no-retention
`provider` object (Phase 23 D1, `ai_core.upstreams`); a chat request also what
its model needs (`ai_core.profiles`). Requests to every other host are as they
were.
"""

import base64
import binascii
import json
from decimal import Decimal, InvalidOperation

import httpx
import openai
from django.conf import settings
from openai import OpenAI

from ai_core import images as image_checks
from ai_core import profiles, purposes, upstreams
from ai_core.adapters.base import (
    AdapterError,
    AdapterResult,
    BaseAdapter,
    EmbedAdapterResult,
    ImageAdapterResult,
    SynthesizeAdapterResult,
    TranscribeAdapterResult,
    parse_retry_after,
    retry_after_of,
    with_image_parts,
)
from ai_core.audio import (
    InvalidAudio,
    normalize_tts_wav,
    parse_pcm_content_type,
    parse_stt_input,
    pcm_to_wav,
)
from ai_core.exceptions import (
    EMPTY_ANSWER,
    KEY_LIMIT,
    NO_CREDIT,
    NO_ROUTE,
    REFUSED,
    UPSTREAM_TROUBLE,
)

# TTS response formats this adapter accepts from a provider. `wav` is the
# local speech server's (Piper via speaches/sidecar); `pcm` is OpenRouter's
# default and, with `mp3`, its only option (spike A1) -- wrapped into WAV
# here so callers only ever see one checked `audio/wav` shape (D3).
_TTS_FORMATS = {"wav", "pcm"}
# OpenRouter reports the PCM rate in the Content-Type
# (`audio/pcm;rate=24000;channels=1`); a bare `audio/pcm` falls back to
# 24 kHz mono, the common default (or the route's `pcm_sample_rate`).
_DEFAULT_PCM_RATE = 24_000


def _wrap_error(exc):
    if isinstance(exc, openai.AuthenticationError):
        return AdapterError("auth_error", retryable=False, safe_message="authentication failed")
    if isinstance(exc, openai.RateLimitError):
        # Phase 19 D6: a pooled row cools this key for the provider's
        # `Retry-After` (capped by the gateway) and rotates at once.
        return AdapterError(
            "rate_limit",
            retryable=True,
            safe_message="rate limited",
            retry_after=retry_after_of(exc),
        )
    if isinstance(exc, (openai.APITimeoutError, openai.APIConnectionError)):
        return AdapterError("timeout", retryable=True, safe_message="connection/timeout error")
    if isinstance(exc, openai.APIStatusError):
        retryable = exc.status_code >= 500
        return AdapterError(
            "provider_error",
            retryable=retryable,
            safe_message=f"provider returned status {exc.status_code}",
        )
    return AdapterError("unknown", retryable=False, safe_message=type(exc).__name__)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _status_of(error):
    """The HTTP status an `error` object names in its `code`, or None."""
    code = _dict(error).get("code")
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    return code if isinstance(code, int) and 400 <= code <= 599 else None


def _openrouter_reason(status, error):
    """Which of OpenRouter's documented refusals this is, or "". Reads the
    body, never returns any of it."""
    error = _dict(error)
    if status == 402:
        return NO_CREDIT
    if status == 403:
        source = _dict(error.get("metadata")).get("limit_source")
        return KEY_LIMIT if source == "openrouter_key_limit" else ""
    if status == 404:
        return NO_ROUTE
    if status == 503 and "routing requirements" in str(error.get("message") or "").lower():
        return NO_ROUTE
    if status in (502, 503, 529):
        return UPSTREAM_TROUBLE
    return ""


def _error_in_answer(error):
    """An `error` object that came with HTTP 200 (or inside a stream) as the
    error its own status would have been."""
    status = _status_of(error)
    if status == 401:
        return AdapterError("auth_error", retryable=False, safe_message="authentication failed")
    if status == 429:
        return AdapterError("rate_limit", retryable=True, safe_message="rate limited")
    if status == 408:
        return AdapterError("timeout", retryable=True, safe_message="provider timed out")
    return AdapterError(
        "provider_error",
        # Without a readable status the server failed while it answered.
        retryable=status is None or status >= 500,
        safe_message=f"provider answered with an error ({status or 'no status'})",
    )


def _decimal_or_none(value):
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        cost = Decimal(str(value))
    except InvalidOperation:
        return None
    return cost if cost.is_finite() and cost >= 0 else None


# Phase 19 D3: OpenRouter's generation ids (the `/generation?id=` lookup key)
# carry this prefix; any other vendor's response id (`chatcmpl-...`) is not a
# lookup key, so it is never recorded as one (no futile correction task).
_GENERATION_ID_PREFIX = "gen-"


def _reported_chat_cost(response, usage):
    """`(reported_cost, generation_id)` of a chat response, parsed tolerantly
    from the documented OpenRouter shape (`usage.cost`, a number in USD
    credits; response `id`) -- see the fixture
    `ai_core/tests/fixtures/openrouter_chat_completion.json` (doc URL and
    date in its header). Absent, malformed, negative or non-numeric -> None
    (the gateway falls back to the configured price); unknown fields are
    ignored. Never reads or returns content."""
    cost = getattr(usage, "cost", None) if usage is not None else None
    if cost is None and usage is not None:
        extra = getattr(usage, "model_extra", None)
        if isinstance(extra, dict):
            cost = extra.get("cost")
    response_id = getattr(response, "id", None)
    generation_id = ""
    if isinstance(response_id, str) and response_id.startswith(_GENERATION_ID_PREFIX):
        generation_id = response_id[:100]
    return _decimal_or_none(cost), generation_id


def _int_or_none(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _invalid_audio(exc):
    return AdapterError(
        "invalid_audio", retryable=False, safe_message=f"invalid audio: {exc.reason}"
    )


# Phase 19 D7 review follow-up: closed refusal codes of a billed image
# answer the adapter will not pass on (`ImageAdapterResult.refusal`; the
# oversize cases use `ai_core.images.TOO_LARGE`).
IMAGE_REFUSED_URL_ONLY = "url_only"
IMAGE_REFUSED_NOT_BASE64 = "not_base64"
# JSON framing (keys, the usage block, ids) allowed around the base64 body.
_IMAGE_RESPONSE_OVERHEAD = 65536


def _image_response_cap():
    """The most bytes of a 200 image response this adapter reads: room for
    one base64 image at `IMAGE_MAX_BYTES` (4/3 of it) plus JSON framing.
    Applied while streaming, so an oversized body is never buffered."""
    return (image_checks.max_bytes() * 4) // 3 + 8 + _IMAGE_RESPONSE_OVERHEAD


def _raise_for_image_status(response):
    status_code = response.status_code
    if status_code in (401, 403):
        raise AdapterError("auth_error", retryable=False, safe_message="authentication failed")
    if status_code == 429:
        raise AdapterError(
            "rate_limit",
            retryable=True,
            safe_message="rate limited",
            retry_after=parse_retry_after(response.headers),
        )
    if status_code >= 400:
        raise AdapterError(
            "provider_error",
            retryable=status_code >= 500,
            safe_message=f"provider returned status {status_code}",
        )


def _read_capped(response, cap):
    """The streamed body, or None as soon as more than `cap` bytes arrived
    (a declared `Content-Length` over the cap is refused before reading).
    Reading stops there: the rest of an oversized body is never pulled."""
    declared = response.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > cap:
                return None
        except ValueError:
            pass
    chunks = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


# Characters an IMAGE_EDIT_ENDPOINT_PATHS value may never hold (a host, a
# parent step, a query, a fragment, a backslash, or any percent-encoding --
# `%2e%2e`, `%2f` -- that would let one through after decoding).
EDIT_PATH_REFUSED = (":", "..", "?", "#", "%", "\\", "//")


class OpenAICompatibleAdapter(BaseAdapter):
    # Test seam (Phase 6 branch 1): an `httpx` transport -- tests set an
    # `httpx.MockTransport` here so the real `openai` client builds real
    # requests that never leave the process. None in production.
    http_transport = None

    def _client(self):
        kwargs = {}
        if self.http_transport is not None:
            kwargs["http_client"] = httpx.Client(transport=self.http_transport)
        return OpenAI(
            api_key=self._api_key(),
            base_url=self.provider.base_url or None,
            timeout=self.read_timeout,
            max_retries=0,  # the gateway owns retry policy
            **kwargs,
        )

    def effective_max_output_tokens(self, params):
        """Phase 19 D4: the caller's `max_tokens`, else the row's
        `max_output_tokens` (sent in its place, `_request_kwargs`), else None
        -- the request carries no cap and the worst case is unknown."""
        cap = params.get("max_tokens")
        if cap is None:
            cap = getattr(self.provider, "max_output_tokens", None) or None
        if cap is None:
            return None
        profile = profiles.profile_of(self.provider)
        return profile.output_cap(cap) if profile else int(cap)

    @staticmethod
    def _image_parts(images):
        """Phase 7b D5: OpenAI-compatible `image_url` parts carrying an
        inline `data:` URL -- never a URL Friday or the provider would fetch
        (fixture `ai_core/tests/fixtures/openai_vision_request.json`)."""
        return [{"type": "image_url", "image_url": {"url": image.data_url()}} for image in images]

    def _request_kwargs(self, messages, params, images=()):
        if images:
            messages = with_image_parts(messages, self._image_parts(images))
        kwargs = {"model": self.provider.model_id, "messages": messages}
        for key in ("max_tokens", "temperature"):
            if key in params:
                kwargs[key] = params[key]
        # Phase 19 D4 (deliberate, tested): a row's `max_output_tokens` is
        # sent only when the caller sent no `max_tokens`; with the field null
        # the request is exactly as before. `params` is never mutated.
        row_cap = getattr(self.provider, "max_output_tokens", None)
        if "max_tokens" not in kwargs and row_cap:
            kwargs["max_tokens"] = int(row_cap)
        kwargs.update(self._routing_kwargs())
        profile = profiles.profile_of(self.provider)
        if profile is not None:
            kwargs.pop("temperature", None)
            cap = self.effective_max_output_tokens(params)
            if cap is not None:
                kwargs["max_tokens"] = cap
            # Next to `provider`, never instead of it.
            kwargs["extra_body"] = {**kwargs["extra_body"], "reasoning": dict(profile.reasoning)}
        return kwargs

    def _routing_kwargs(self):
        """Phase 23 D1: `extra_body.provider` (no retention, plus `only`) for
        a row that points at OpenRouter -- always, there is no switch; {} for
        every other host, whose requests stay as they were. A malformed
        `upstream_providers` sends nothing."""
        try:
            preferences = upstreams.provider_preferences(self.provider)
        except ValueError as exc:
            raise AdapterError("invalid_request", retryable=False, safe_message=str(exc)) from exc
        return {} if preferences is None else {"extra_body": {"provider": preferences}}

    def _error(self, exc):
        """`_wrap_error`, plus OpenRouter's reason; an error object inside a
        stream arrives as a bare `APIError`."""
        error = getattr(exc, "body", None)
        status = getattr(exc, "status_code", None)
        if self._is_refusal(_dict(error).get("code")):
            return self._refused()
        if type(exc) is openai.APIError:
            wrapped, status = _error_in_answer(error), _status_of(error)
        else:
            wrapped = _wrap_error(exc)
        return self._with_reason(wrapped, status, error)

    def _with_reason(self, wrapped, status, error):
        if upstreams.is_openrouter(self.provider):
            wrapped.reason = _openrouter_reason(status, error)
        return wrapped

    def _is_refusal(self, code):
        """Did the Mac's own model decline (Phase 23 D13)? Its helper answers
        422 with one of these codes (`node/friday-model`)."""
        return purposes.is_apple_local(self.provider) and code in ("refusal", "guardrail")

    @staticmethod
    def _refused():
        # Final for this row: the next eligible row is asked at once.
        return AdapterError(REFUSED, retryable=False, safe_message="the model declined")

    def _refuse_declined(self, choice):
        """The helper never sends a refusal as an answer; if one arrives in
        OpenAI's own fields all the same, it is still an error."""
        if purposes.is_apple_local(self.provider) and (
            choice.finish_reason == "content_filter" or getattr(choice.message, "refusal", None)
        ):
            raise self._refused()

    def _refuse_error_answer(self, answer):
        """OpenRouter may answer 200 with an `error` instead of an answer."""
        error = _dict(getattr(answer, "model_extra", None)).get("error")
        if error:
            raise self._with_reason(_error_in_answer(error), _status_of(error), error)

    def _refuse_empty_answer(self, result):
        """The limit was spent before the first word (thinking counts towards
        it): an error, not an empty answer. It was billed."""
        if (
            result.finish_reason == "length"
            and not result.text.strip()
            and upstreams.is_openrouter(self.provider)
        ):
            raise AdapterError(
                EMPTY_ANSWER,
                retryable=False,
                safe_message="output limit reached before any text",
                billed=result,
            )
        return result

    def _upstream(self, response):
        """The upstream an OpenRouter answer names; "" for other hosts."""
        if not upstreams.is_openrouter(self.provider):
            return ""
        return upstreams.reported_upstream(response)

    def complete(self, messages, params, *, purpose="", images=()):
        kwargs = self._request_kwargs(messages, params, images)
        try:
            response = self._client().chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 — mapped to safe errors
            raise self._error(exc) from exc
        self._refuse_error_answer(response)
        if not response.choices:
            raise AdapterError(
                "provider_error", retryable=True, safe_message="the answer has no choices"
            )
        choice = response.choices[0]
        self._refuse_error_answer(choice)
        self._refuse_declined(choice)
        if choice.finish_reason == "error":
            raise self._with_reason(_error_in_answer(None), None, None)
        usage = response.usage
        reported_cost, generation_id = _reported_chat_cost(response, usage)
        result = AdapterResult(
            # Only the answer: a model's thinking (`reasoning`) is never read.
            text=choice.message.content or "",
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            finish_reason=choice.finish_reason or "",
            raw_usage={
                "prompt_tokens": getattr(usage, "prompt_tokens", 0),
                "completion_tokens": getattr(usage, "completion_tokens", 0),
            },
            reported_cost=reported_cost,
            generation_id=generation_id,
            upstream=self._upstream(response),
        )
        return self._refuse_empty_answer(result)

    def stream(self, messages, params, *, purpose=""):
        text_parts = []
        usage = None
        usage_chunk = None
        finish_reason = ""
        upstream = ""
        try:
            response = self._client().chat.completions.create(
                stream=True,
                stream_options={"include_usage": True},
                **self._request_kwargs(messages, params),
            )
            for chunk in response:
                upstream = upstream or self._upstream(chunk)
                if chunk.usage is not None:
                    usage = chunk.usage
                    usage_chunk = chunk
                if chunk.choices:
                    if chunk.choices[0].finish_reason:
                        finish_reason = chunk.choices[0].finish_reason
                    if finish_reason == "error":
                        raise self._with_reason(_error_in_answer(None), None, None)
                    # Only the answer: a chunk with nothing but the model's
                    # thinking (`reasoning`) has no `content` and is skipped.
                    delta = getattr(chunk.choices[0].delta, "content", None)
                    if delta:
                        text_parts.append(delta)
                        yield delta
        except AdapterError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._error(exc) from exc
        text = "".join(text_parts)
        if usage is not None:
            reported_cost, generation_id = _reported_chat_cost(usage_chunk, usage)
            result = AdapterResult(
                text=text,
                input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                output_tokens=getattr(usage, "completion_tokens", 0) or 0,
                finish_reason=finish_reason,
                raw_usage={"prompt_tokens": usage.prompt_tokens},
                reported_cost=reported_cost,
                generation_id=generation_id,
                upstream=upstream,
            )
            return self._refuse_empty_answer(result)
        # Endpoint did not report usage — estimate, but never skip accounting.
        result = AdapterResult(
            text=text,
            input_tokens=sum(self.estimate_tokens(str(m.get("content", ""))) for m in messages),
            output_tokens=self.estimate_tokens(text),
            finish_reason=finish_reason,
            usage_estimated=True,
            upstream=upstream,
        )
        return self._refuse_empty_answer(result)

    def embed(self, texts, *, purpose=""):
        kwargs = {"model": self.provider.model_id, "input": texts, **self._routing_kwargs()}
        if upstreams.is_openrouter(self.provider):
            # The SDK would ask for base64, which not every model behind
            # OpenRouter is documented to know.
            kwargs["encoding_format"] = "float"
        try:
            response = self._client().embeddings.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 — mapped to safe errors
            raise self._error(exc) from exc
        self._refuse_error_answer(response)
        if not isinstance(response.data, list):
            raise AdapterError(
                "provider_error", retryable=True, safe_message="the answer has no vectors"
            )
        vectors = [item.embedding for item in response.data]
        usage = response.usage
        input_tokens = getattr(usage, "prompt_tokens", 0) or 0
        # Phase 23 D1: read like a chat answer's (absent = priced from the row).
        reported_cost, generation_id = _reported_chat_cost(response, usage)
        reported = {
            "reported_cost": reported_cost,
            "generation_id": generation_id,
            "upstream": self._upstream(response),
        }
        if not input_tokens:
            input_tokens = sum(self.estimate_tokens(t) for t in texts)
            return EmbedAdapterResult(
                vectors=vectors, input_tokens=input_tokens, usage_estimated=True, **reported
            )
        return EmbedAdapterResult(
            vectors=vectors,
            input_tokens=input_tokens,
            raw_usage={"prompt_tokens": input_tokens},
            **reported,
        )

    # --- speech (Phase 6 D3/D4, ADR-011) ---

    def transcribe(self, audio, *, content_type="", params=None, purpose=""):
        """`POST {base_url}/audio/transcriptions` (multipart). The input must
        be D3's 16 kHz mono PCM16 WAV within `VOICE_MAX_UTTERANCE_SECONDS`;
        `audio_seconds` comes from that validated header, never from the
        provider's response. A provider-reported `usage.cost` (OpenRouter)
        is passed through as `reported_cost`."""
        params = params or {}
        try:
            info = parse_stt_input(audio, max_seconds=settings.VOICE_MAX_UTTERANCE_SECONDS)
        except InvalidAudio as exc:
            raise _invalid_audio(exc) from exc
        kwargs = {
            "model": self.provider.model_id,
            "file": ("utterance.wav", bytes(audio), "audio/wav"),
            "response_format": "json",
        }
        if params.get("language"):
            kwargs["language"] = params["language"]
        try:
            raw = self._client().audio.transcriptions.with_raw_response.create(**kwargs)
            body = raw.http_response.json()
        except AdapterError:
            raise
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise AdapterError(
                "provider_error", retryable=False, safe_message="transcription response not JSON"
            ) from exc
        except Exception as exc:  # noqa: BLE001 — mapped to safe errors
            raise _wrap_error(exc) from exc
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str):
            raise AdapterError(
                "provider_error", retryable=False, safe_message="transcription has no text"
            )
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        output_tokens = _int_or_none(usage.get("output_tokens"))
        return TranscribeAdapterResult(
            text=text,
            audio_seconds=info.seconds,
            input_tokens=_int_or_none(usage.get("input_tokens")) or 0,
            output_tokens=(
                output_tokens if output_tokens is not None else self.estimate_tokens(text)
            ),
            # Numbers only: never the transcript or any provider string.
            raw_usage={
                k: v
                for k, v in usage.items()
                if isinstance(v, int | float) and not isinstance(v, bool)
            },
            usage_estimated=output_tokens is None,
            reported_cost=_decimal_or_none(usage.get("cost")),
            generation_id=str(raw.headers.get("x-generation-id") or body.get("id") or "")[:100],
            language=str(body.get("language") or params.get("language") or "")[:16],
        )

    def synthesize(self, text, *, params=None, purpose=""):
        """`POST {base_url}/audio/speech`. `params["voice"]` is required;
        `params["response_format"]` is `wav` (default, local server) or
        `pcm` (OpenRouter). The bytes returned are always a checked PCM16
        WAV within `VOICE_TTS_MAX_SECONDS` -- non-WAV, oversized or
        malformed output is `invalid_audio`, never passed through."""
        params = params or {}
        voice = params.get("voice") or ""
        response_format = params.get("response_format") or "wav"
        if not voice or response_format not in _TTS_FORMATS:
            raise AdapterError(
                "invalid_request", retryable=False, safe_message="TTS voice/format not configured"
            )
        try:
            raw = self._client().audio.speech.with_raw_response.create(
                model=self.provider.model_id,
                voice=voice,
                input=text,
                response_format=response_format,
            )
            content = raw.http_response.content
        except AdapterError:
            raise
        except Exception as exc:  # noqa: BLE001 — mapped to safe errors
            raise _wrap_error(exc) from exc
        content_type = (raw.headers.get("content-type") or "").lower()
        try:
            if response_format == "pcm" or content_type.startswith(("audio/pcm", "audio/l16")):
                rate, channels = parse_pcm_content_type(
                    content_type,
                    default_rate=params.get("pcm_sample_rate") or _DEFAULT_PCM_RATE,
                )
                content = pcm_to_wav(content, sample_rate=rate, channels=channels)
            wav, info = normalize_tts_wav(content, max_seconds=settings.VOICE_TTS_MAX_SECONDS)
        except InvalidAudio as exc:
            raise _invalid_audio(exc) from exc
        return SynthesizeAdapterResult(
            audio=wav,
            content_type="audio/wav",
            audio_seconds=info.seconds,
            input_tokens=self.estimate_tokens(text),
            usage_estimated=True,
            generation_id=str(raw.headers.get("x-generation-id") or "")[:100],
        )

    # --- images (Phase 19 D7, ADR-023) ---

    def _image_url(self):
        paths = getattr(settings, "IMAGE_ENDPOINT_PATHS", None) or {}
        path = str(paths.get(self.provider.name) or "images/generations").strip("/")
        return f"{(self.provider.base_url or '').rstrip('/')}/{path}"

    def _image_edit_url(self):
        """Phase 7b D6: `{base_url}/images/edits`, or the row's PATH from
        `IMAGE_EDIT_ENDPOINT_PATHS` -- always on the row's own `base_url`
        (a configured value naming a host or leaving the path is refused,
        no request; so is any percent-encoding, backslash or fragment, so
        `%2e%2e` / `%2f` cannot spell a `..` or `//` the check misses)."""
        paths = getattr(settings, "IMAGE_EDIT_ENDPOINT_PATHS", None) or {}
        raw = str(paths.get(self.provider.name) or "images/edits")
        path = raw.strip("/")
        if not path or raw.startswith("//") or any(token in path for token in EDIT_PATH_REFUSED):
            raise AdapterError(
                "invalid_request", retryable=False, safe_message="image edit path refused"
            )
        return f"{(self.provider.base_url or '').rstrip('/')}/{path}"

    def generate_image(self, prompt, *, params=None, purpose="", reference_image=None):
        """`POST {base_url}/images/generations` (the OpenAI images shape; a
        local image server) or, for a row named in `IMAGE_ENDPOINT_PATHS`,
        that path (OpenRouter documents `POST /api/v1/images` with the same
        request and response shape). Request: `model`, `prompt`, `n`, `size`
        and `response_format="b64_json"` -- the image comes back inline;
        a response carrying only a `url` is refused (Friday never fetches
        a provider-chosen URL). The body is STREAMED with a running byte
        count (`_read_capped`): a 200 over the cap stops being read at the
        cap. A billed answer the adapter refuses (URL-only, invalid base64,
        over the cap) comes back as `ImageAdapterResult(refusal=...)` with
        the reported cost, not as an exception (see `_image_result`).

        The response is parsed tolerantly from the documented shape
        (fixtures `ai_core/tests/fixtures/openai_images_generation.json`
        and `openrouter_images.json`, doc URLs and dates in their headers):
        unknown fields ignored, `usage.cost` (OpenRouter, USD) is the
        reported cost when present and numeric, a `gen-` response `id` the
        generation id. The bytes are NOT trusted here: the gateway checks
        every image (`ai_core.images.inspect`). No prompt text ever reaches
        an error message."""
        params = params or {}
        body = {
            "model": self.provider.model_id,
            "prompt": prompt,
            "n": int(params.get("n") or 1),
            "response_format": "b64_json",
        }
        if params.get("size"):
            body["size"] = str(params["size"])
        # Phase 7b D6: with a reference image, the OpenAI images-edit shape
        # -- `multipart/form-data` (the same fields as text form values plus
        # one `image` part) to `images/edits` on the row's own host (fixture
        # `ai_core/tests/fixtures/openai_images_edit_request.json`). The
        # response is read, capped and checked exactly as below.
        if reference_image is not None:
            url = self._image_edit_url()
            extension = "png" if reference_image.content_type == image_checks.PNG else "jpg"
            request = {
                "data": {key: str(value) for key, value in body.items()},
                "files": {
                    "image": (
                        f"reference.{extension}",
                        reference_image.data,
                        reference_image.content_type,
                    )
                },
            }
        else:
            url = self._image_url()
            request = {"json": body}
        api_key = self._api_key()
        read_timeout = max(
            float(self.read_timeout or 0), float(getattr(settings, "IMAGE_TIMEOUT_READ", 180))
        )
        cap = _image_response_cap()
        try:
            with (
                httpx.Client(
                    transport=self.http_transport,
                    timeout=httpx.Timeout(read_timeout, connect=self.connect_timeout),
                ) as client,
                client.stream(
                    "POST",
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    **request,
                ) as response,
            ):
                _raise_for_image_status(response)
                raw = _read_capped(response, cap)
        except httpx.HTTPError as exc:
            raise AdapterError(
                "timeout", retryable=True, safe_message="connection/timeout error"
            ) from exc
        if raw is None:
            # A 200 over the cap: the provider answered (and billed), so
            # this is a refused output, not a provider failure -- the
            # gateway keeps the configured cost and does not fall back.
            # Nothing past the cap was read.
            return ImageAdapterResult(images=[], refusal=image_checks.TOO_LARGE)
        return self._image_result(raw)

    def _image_result(self, raw):
        """Parse a 200 image response body (bytes, already capped). The
        cost, generation id and token counts are read FIRST, so an answer
        refused below (URL-only, invalid base64, an image over the cap)
        still carries what the provider reported -- it is returned as an
        `ImageAdapterResult` with `refusal` set and no images, never raised:
        the provider was paid, and the gateway records that attempt as the
        call's final `invalid_output` row with its cost (no fallback)."""
        limit = image_checks.max_bytes()
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise AdapterError(
                "provider_error", retryable=False, safe_message="image response not JSON"
            ) from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list) or not data:
            raise AdapterError(
                "provider_error", retryable=False, safe_message="image response has no data"
            )
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        response_id = payload.get("id")
        generation_id = ""
        if isinstance(response_id, str) and response_id.startswith(_GENERATION_ID_PREFIX):
            generation_id = response_id[:100]
        input_tokens = _int_or_none(usage.get("prompt_tokens"))
        if input_tokens is None:
            input_tokens = _int_or_none(usage.get("input_tokens"))
        output_tokens = _int_or_none(usage.get("completion_tokens"))
        if output_tokens is None:
            output_tokens = _int_or_none(usage.get("output_tokens"))
        meta = {
            "input_tokens": input_tokens or 0,
            "output_tokens": output_tokens or 0,
            # Numbers only: never a prompt or a provider string.
            "raw_usage": {
                k: v
                for k, v in usage.items()
                if isinstance(v, int | float) and not isinstance(v, bool)
            },
            "reported_cost": _decimal_or_none(usage.get("cost")),
            "generation_id": generation_id,
        }
        images = []
        content_type = ""
        for item in data:
            encoded = item.get("b64_json") if isinstance(item, dict) else None
            if not isinstance(encoded, str) or not encoded:
                # A URL-only answer: Friday never fetches a provider URL.
                return ImageAdapterResult(images=[], refusal=IMAGE_REFUSED_URL_ONLY, **meta)
            if len(encoded) > (limit * 4) // 3 + 8:
                return ImageAdapterResult(images=[], refusal=image_checks.TOO_LARGE, **meta)
            try:
                images.append(base64.b64decode(encoded, validate=True))
            except (binascii.Error, ValueError):
                return ImageAdapterResult(images=[], refusal=IMAGE_REFUSED_NOT_BASE64, **meta)
            media_type = item.get("media_type")
            if not content_type and isinstance(media_type, str):
                content_type = media_type[:40]
        return ImageAdapterResult(images=images, content_type=content_type, **meta)

    def generation_cost(self, generation_id):
        """OpenRouter's generation lookup, `GET {base_url}/generation?id=`:
        the final `total_cost` (USD) of an earlier call, or None while it is
        not yet available (404) or absent. Used only by
        `ai_core.tasks.correct_usage_cost` when a response carried no cost
        (spike A1: `/audio/speech` returns raw bytes, no usage)."""
        url = f"{(self.provider.base_url or '').rstrip('/')}/generation"
        api_key = self._api_key()
        try:
            with httpx.Client(
                transport=self.http_transport,
                timeout=httpx.Timeout(self.read_timeout, connect=self.connect_timeout),
            ) as client:
                response = client.get(
                    url,
                    params={"id": generation_id},
                    headers={"Authorization": f"Bearer {api_key}"},
                )
        except httpx.HTTPError as exc:
            raise AdapterError(
                "timeout", retryable=True, safe_message="connection/timeout error"
            ) from exc
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise AdapterError(
                "provider_error",
                retryable=response.status_code >= 500 or response.status_code == 429,
                safe_message=f"provider returned status {response.status_code}",
            )
        try:
            data = response.json().get("data") or {}
        except (ValueError, AttributeError):
            return None
        return _decimal_or_none(data.get("total_cost")) if isinstance(data, dict) else None

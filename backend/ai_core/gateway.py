"""InferenceGateway — the single door for every LLM call (ADR-003).

Guarantees (ADR-003 amendment 2026-11-20, implemented by ADR-023 / Phase 19
branch 1a):
- One ModelUsage row per provider ATTEMPT -- every adapter request, each
  retry and each fallback included -- and exactly ONE FINAL row
  (`is_final=True`) per gateway call: the served attempt or, on total
  failure, the last attempt. Success, failure, timeout, retry-then-success,
  fallback, streaming completion and client disconnect are all accounted.
  A budget refusal and a no-provider failure are one final row each (no
  adapter request was made). All rows of a call share `call_id` ("one
  gateway call" IS one `call_id`) and are numbered by `attempt` from 1.
  A failed attempt row carries its own provider, routing reason, error
  type and cost (0 unless the provider reported one); the final row alone
  carries `context_report["attempts"]` (the summary list) and
  `context_report["compression"]`, so neither is multiplied by retries.
- `latency_ms` on every row is the time from the call's start to the end
  of that attempt (the final row's figure is the whole call, as before).
- Budgets hold across attempts (Phase 19 D3/D4, ADR-023): every METERED
  attempt (an effectively cloud or priced row) is reserved at its worst-case
  estimate before its adapter request -- its row committed `in_flight` on
  the reservation alias (`ai_core.reservations`), checked against every
  covering budget -- and closed there after the call; a refused or
  unreservable candidate is skipped without a request. A metered
  chat/embedding row with no price/ceiling (or no known output cap) never
  serves a budgeted purpose. Unmetered (local, fake) attempts are written
  on `default` after the call, as before.
- Routing (Phase 19 D5/D6, ADR-023): a purpose's chain is walked whole, a
  hint orders candidates, a provider cooling down after repeated failures
  is skipped (chained/hinted purposes only); a personal-data call whose
  primary is local never falls back to cloud (L2) and a local-only call
  reaches local rows only (L3). Without a chain or hint, selection is the
  old primary + one fallback.
- Key pools (Phase 19 D6, ADR-023, `ai_core.pools`): a row may carry
  several of the owner's own keys (env var names; slot 0 is
  `api_key_env_var`). Sticky selection takes the first slot that is set and
  not cooling; on a 429 the attempt row is written, that slot cools for the
  provider's `Retry-After` (capped) and the next slot is tried at once,
  without the backoff sleep; an auth error cools one slot for an hour.
  Every slot attempt is its own row (reserved first when metered). A row
  without a pool behaves exactly as before.
- Real API keys never touch the database, logs or error messages; a row
  names only the key slot (`context_report["key_slot"]`), never a value.
- Fully mockable: tests patch `ai_core.gateway.get_adapter`.

`complete(..., on_usage=callback)` invokes `callback(usage)` exactly once, with
the FINAL row, right after it is persisted, on every accounted path; it is
never called for a non-final attempt row. `GatewayResult.usage` (and the
other result types' `.usage`) is that same final row. Callers must not raise
from the callback and must never create a ModelUsage row themselves.

`record_external_usage()` (module-level, not a method) is the single
exception to "every ModelUsage row comes from complete()/embed()": an
external CLI coding agent (`harness`, Phase 2, ADR-008 decision 1) runs
out of process, so there is no provider adapter for the gateway's own
retry/fallback machinery to drive. ADR-008 is explicit that this usage
"is reported through the InferenceGateway as ModelUsage," not written
around it — this function is that reporting path, and it is the *only*
place outside `complete()`/`embed()`'s own internal `_finalize` that may
construct a `ModelUsage` row. `harness` must never import `ModelUsage`
directly.
"""

import logging
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal

from django.conf import settings
from django.db import DatabaseError, transaction

from ai_core import budgets, compression, metering, pools, purposes, reservations, routing
from ai_core import vision as image_inputs
from ai_core.adapters import AdapterError, effective_max_output_tokens, get_adapter
from ai_core.audio import wav_seconds_or_zero
from ai_core.exceptions import BudgetExceeded, GatewayError, NoProviderAvailable
from ai_core.models import ModelProvider, ModelUsage
from ai_core.routing import LOCAL, effective_locality
from ai_core.upstreams import may_receive_personal_data
from core.context import get_request_id
from core.unattended import current as unattended_current
from core.unattended import deny_purpose_if_unattended

logger = logging.getLogger(__name__)

_MTOK = Decimal(1_000_000)
_COST_PRECISION = Decimal("0.000001")
_AUDIO_CAPABILITIES = {ModelProvider.Capability.STT, ModelProvider.Capability.TTS}
# TTS params every call starts from; the provider defaults and the language
# route (A2) override them per provider (`_tts_params`).
_TTS_PARAM_KEYS = ("voice", "response_format", "pcm_sample_rate")


def record_external_usage(
    *,
    workspace,
    purpose,
    backend,
    input_tokens,
    output_tokens,
    estimated_cost,
    latency_ms,
    success,
    actor=None,
    error_type="",
    context_report=None,
    routing_reason="",
):
    """Record one `ModelUsage` row for a call that ran entirely out of
    process (no `ModelProvider`, no adapter, no gateway retry/fallback
    logic — the caller already made and finished the call itself).

    Unlike `complete()`/`embed()`'s own `_finalize`, there is no
    `ModelProvider` fronting this call (`provider=None`, matching
    `ModelUsage.provider`'s nullable "no provider available" contract,
    `ai_core/models.py:130`) and no adapter-estimated cost to compute —
    `estimated_cost` is the caller's own already-known figure (e.g. an
    external CLI's own reported cost), taken as given, not derived from a
    `ModelProvider`'s per-token pricing. `request_id` is read from the
    active request the same way `_finalize` already does, so external and
    in-process rows correlate the same way. There is no provider to have
    routed to, so `routing_reason` (Phase 5 D11) is the caller's own reason
    for picking the external agent -- e.g. the harness job's
    `agent_routing_reason` ("policy:default" | "owner_selected" |
    "policy:cross_vendor") -- so external rows explain themselves the way
    in-process rows do; empty when the caller has none."""
    user = actor if getattr(actor, "is_authenticated", False) else None
    return ModelUsage.objects.create(
        workspace=workspace,
        user=user,
        provider=None,
        prompt_version=None,
        purpose=purpose,
        request_id=get_request_id() or "",
        backend=backend,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        latency_ms=latency_ms,
        success=success,
        error_type=error_type or "",
        routing_reason=routing_reason or "",
        estimated_cost=estimated_cost,
        context_report=dict(context_report or {}),
        # Phase 19 D2: an external call is one final row of its own call.
        call_id=uuid.uuid4(),
        attempt=1,
        is_final=True,
    )


class _Call:
    """The accounting state of ONE gateway call (Phase 19 D2): its
    `call_id`, the caller's context, the attempt counter and summary, the
    compression block (written on the final row only) and the last attempt
    row (promoted to final on total failure)."""

    __slots__ = (
        "call_id",
        "purpose",
        "actor",
        "workspace",
        "prompt_version",
        "started",
        "base_report",
        "on_usage",
        "compression",
        "summary",
        "count",
        "last_row",
        "last_row_db",
        "capability",
        "params",
        "input_tokens",
        "units",
        "budgets",
        "session",
        "all_cooling",
        "key_slot_pin",
        "read_timeout",
        "retry_timeouts",
    )

    def __init__(
        self, *, purpose, actor, workspace, prompt_version, started, base_report, on_usage
    ):
        self.call_id = uuid.uuid4()
        self.purpose = purpose
        self.actor = actor
        self.workspace = workspace
        self.prompt_version = prompt_version
        self.started = started
        self.base_report = base_report
        self.on_usage = on_usage
        self.compression = None
        self.summary = []
        self.count = 0
        self.last_row = None
        self.last_row_db = "default"
        # Phase 19 D4: what a metered attempt's worst-case estimate needs.
        self.capability = ModelProvider.Capability.CHAT
        self.params = {}
        self.input_tokens = 0
        self.units = 0
        self.budgets = []
        self.session = ""
        # Phase 19 D6: selection emptied only because every candidate cools.
        self.all_cooling = False
        # Phase 19 D6: a pinned key slot (`only_key_slot`, preflight's
        # `--pool-calls`): that slot only, no rotation, cooldowns ignored.
        self.key_slot_pin = None
        # Phase 22 D5: this call's own read timeout (None = the gateway's),
        # and whether a timeout is tried again on the same row.
        self.read_timeout = None
        self.retry_timeouts = True

    def next_attempt(self):
        self.count += 1
        return self.count


@dataclass
class _Reservation:
    """A metered attempt's committed `in_flight` row and its estimate."""

    row: ModelUsage
    estimate: Decimal
    # The connection that holds the row: the reservation alias, or
    # `default` for an unbudgeted purpose whose alias insert failed.
    db: str = "default"
    unbudgeted_fallback: bool = False


class _AttemptSkipped(Exception):  # noqa: N818 -- control flow, never escapes the gateway
    """A metered candidate the gateway did not send (Phase 19 D4): the
    attempts-summary `entry`, and the budget `refusal` when a cap refused it
    (else the reservation step itself was unavailable)."""

    def __init__(self, entry, *, refusal=None):
        self.entry = entry
        self.refusal = refusal
        super().__init__(entry.get("skipped", ""))


class _Failure:
    """Why no attempt of a call was served: the last adapter error, the
    first budget refusal, whether a reservation was unavailable and whether
    a pooled provider was skipped because every key slot was cooling."""

    __slots__ = ("last_error", "refusal", "unavailable", "cooling")

    def __init__(self):
        self.last_error = None
        self.refusal = None
        self.unavailable = False
        self.cooling = False

    def skip(self, call, skipped):
        call.summary.append(skipped.entry)
        if skipped.refusal is not None:
            self.refusal = self.refusal or skipped.refusal
        else:
            self.unavailable = True


class _KeyCursor:
    """One provider's key slot within one call (Phase 19 D6). A row without
    a pool, or a pinned slot, stays on one slot (no rotation, as before); a
    pooled row starts on its sticky slot and rotates on a 429 or an auth
    error -- cooling the slot it leaves -- until no usable slot is left."""

    __slots__ = ("provider", "pooled", "slot", "tried")

    def __init__(self, provider, pinned=None):
        self.provider = provider
        self.pooled = pinned is None and pools.is_pool(provider)
        self.tried = set()
        self.slot = pinned if pinned is not None else pools.pick_slot(provider)
        self._mark()

    def _mark(self):
        # The attempt rows and summary entries read these (an index only).
        self.provider._key_slot = self.slot or 0
        self.provider._key_pooled = self.pooled

    def rotates_on(self, exc):
        return self.pooled and exc.error_type in pools.ROTATING_ERRORS

    def rotate(self, exc):
        """Cool the current slot (`Retry-After` / 1 h) and move to the next
        usable one; False when none is left (the call moves on)."""
        pools.cool_slot(self.provider, self.slot, exc.error_type, exc.retry_after)
        self.tried.add(self.slot)
        following = pools.pick_slot(self.provider, exclude=self.tried)
        if following is None:
            return False
        self.slot = following
        self._mark()
        return True


@dataclass
class GatewayResult:
    text: str
    usage: ModelUsage
    finish_reason: str = ""


@dataclass
class EmbeddingGatewayResult:
    vectors: list
    usage: ModelUsage


@dataclass
class TranscribeGatewayResult:
    text: str
    usage: ModelUsage
    audio_seconds: float = 0.0
    language: str = ""


@dataclass
class SynthesizeGatewayResult:
    audio: bytes
    usage: ModelUsage
    content_type: str = "audio/wav"
    audio_seconds: float = 0.0


@dataclass
class ImageGatewayResult:
    """Phase 19 D7: the checked images (`ai_core.images.ImageInfo` + bytes,
    in `images` as `(bytes, info)` pairs) and the call's FINAL usage row."""

    images: list
    usage: ModelUsage


class InferenceGateway:
    backend = "in_process"

    def __init__(self):
        self.max_retries = getattr(settings, "AI_MAX_RETRIES", 2)
        self.backoff_seconds = getattr(settings, "AI_RETRY_BACKOFF_SECONDS", 0.5)
        self.connect_timeout = getattr(settings, "AI_TIMEOUT_CONNECT", 10)
        self.read_timeout = getattr(settings, "AI_TIMEOUT_READ", 60)

    # --- public API ---

    def complete(
        self,
        purpose,
        messages,
        *,
        actor=None,
        workspace=None,
        prompt_version=None,
        stream=False,
        params=None,
        context_report=None,
        on_usage=None,
        personal_data=False,
        budget_session="",
        only_provider=None,
        local_only=False,
        only_key_slot=None,
        images=(),
        read_timeout=None,
        retry_timeouts=True,
    ):
        """One chat completion (or, with `stream=True`, a generator of
        chunks). Provider selection -- including the `personal_data` filter
        -- runs eagerly here, before any generator exists, so the streaming
        path can never reach a provider the synchronous path would refuse.

        `personal_data=True` (D5, ADR-010 decision 5): the messages carry
        personal-class data, so only providers with
        `personal_data_allowed=True` are eligible -- primary AND fallback.
        With none, the call fails closed (`NoProviderAvailable`, one final
        `ModelUsage` row, `routing_reason="personal_data_required"`); there
        is never a silent fallback to a cloud provider. Phase 19 L2 (D5): when
        the selected primary is (effectively) local, every later candidate
        must be local too.

        `local_only=True` (L3, also any purpose in
        `settings.AI_LOCAL_ONLY_PURPOSES`): only (effectively) local rows,
        primary included; with none the call fails closed
        (`routing_reason="local_only_required"`).

        Routing (Phase 19 D6): a purpose with a chain
        (`settings.AI_ROUTING_CHAINS`) walks the chain's eligible rows in
        order (`chain:<i>`); a purpose with a hint orders its candidates by
        cost/latency/quality (`hint:<kind>`); both skip a provider cooling
        down after repeated failures. Without a chain or hint the selection
        is today's (primary + one fallback).

        Key pools (Phase 19 D6): a pooled row rotates to its next key slot on
        a 429 (no backoff sleep, `Retry-After` honoured) or an auth error.
        `only_key_slot` (with `only_provider` only: preflight's owner-gated
        `--pool-calls`) pins the call to that slot of the pinned row -- no
        rotation, slot cooldowns ignored.

        Budgets (A3): a configured `AIBudget` covering `purpose` is checked
        first, also eagerly; a refusal raises `BudgetExceeded` with one
        `budget_exceeded` row. Token cost cannot be known before the call,
        so a chat call is refused only once its window is already spent.

        `only_provider` (a `ModelProvider.name`; Phase 5 closeout, used by
        `manage.py preflight`) restricts selection to that one row -- still
        only if it is active, keyed and allowed for `personal_data`; there
        is no fallback. Same accounting: one row per attempt, one final.

        `images` (Phase 7b D5, ADR-027 decision 3): up to
        `AI_VISION_MAX_IMAGES` `ai_core.vision.ImageAttachment`s for the last
        user message. With any, selection keeps ONLY `supports_vision` rows
        -- primary and every fallback, with `personal_data` and `local_only`
        still applied on top; none -> `NoProviderAvailable` with
        `routing_reason="vision_required"` (one final row), never a silent
        text-only call. `stream=True` with images, too many images, or an
        attachment that fails its re-check is a `ValueError` before any row.
        Each picture adds `vision.estimated_tokens` to the worst-case input
        estimate; every row of the call records `context_report["vision"]`
        (type, dimensions, size, sha256 -- never the bytes).

        `read_timeout` (Phase 22 D5, seconds; None = `AI_TIMEOUT_READ`) is
        for a call that is known to be slow. With `retry_timeouts=False` a
        `timeout` (the adapters' code for a failed connection too) ends this
        row's attempts and the call moves to the next candidate -- of the
        same selection, so `local_only` still holds. Such a timeout does not
        count towards the row's cooldown: it says the request was heavy, not
        that the row is down, and must not take it away from other
        purposes."""
        deny_purpose_if_unattended(purpose)
        images = self._checked_images(images, stream=stream, messages=messages)
        started = time.monotonic()
        merged_params = dict(prompt_version.model_params) if prompt_version else {}
        merged_params.update(params or {})
        base_report = self._base_report(context_report, personal_data, budget_session)
        image_tokens = 0
        if images:
            base_report["vision"] = image_inputs.report(images)
            image_tokens = base_report["vision"]["estimated_image_tokens"]
        call = self._new_call(
            purpose=purpose,
            actor=actor,
            workspace=workspace,
            prompt_version=prompt_version,
            started=started,
            base_report=base_report,
            on_usage=on_usage,
        )
        call.key_slot_pin = self._key_slot_pin(only_provider, only_key_slot)
        call.read_timeout = read_timeout
        call.retry_timeouts = bool(retry_timeouts)
        self._prepare_metering(
            call,
            capability=ModelProvider.Capability.CHAT,
            params=merged_params,
            session=budget_session,
        )
        local_only = bool(local_only) or routing.local_only_purpose(purpose)
        # The cost hint orders by worst-case estimate; refined after
        # compression below for the reservations.
        call.input_tokens = metering.message_tokens(messages) + image_tokens

        selection = {
            "capability": ModelProvider.Capability.CHAT,
            "purpose": purpose,
            "personal_data": personal_data,
            "only_provider": only_provider,
            "skip_reason": self._skip_rule(call),
            "local_only": local_only,
            "call": call,
            "vision": bool(images),
        }
        self._enforce_budget(
            call,
            capability=ModelProvider.Capability.CHAT,
            personal_data=personal_data,
            units=0,
            session=budget_session,
            selection=selection,
        )
        providers = self._select_providers(**selection, skipped=call.summary)
        if not providers:
            raise self._no_provider_error(
                call, personal_data=personal_data, local_only=local_only, vision=bool(images)
            )

        # Phase 8B D11: the pre-send compression stage, after budget and
        # provider selection, before any adapter call (sync and stream alike).
        # Off by default; with it off the messages are passed through as-is.
        # Computed once per call; its block is written on the final row only
        # (Phase 19 D2), so attempt rows never multiply it.
        messages, compression_report = compression.apply(
            purpose, messages, model=providers[0].model_id, personal_data=personal_data
        )
        call.compression = compression_report
        # Phase 19 D4: the worst-case input of every metered attempt is the
        # messages actually sent (after compression) -- plus, Phase 7b D5,
        # each picture's estimate (compression never touches the images).
        call.input_tokens = metering.message_tokens(messages) + image_tokens

        if stream:
            return self._stream_generator(call, messages, providers, merged_params)
        return self._complete_sync(call, messages, providers, merged_params, images)

    @staticmethod
    def _checked_images(images, *, stream, messages):
        """Phase 7b D5: the call's pictures as a tuple, re-checked -- or a
        `ValueError` (a programming error: callers check first) before any
        row is written."""
        images = tuple(images or ())
        if not images:
            return ()
        if stream:
            raise ValueError("a streaming completion does not take images")
        if len(images) > image_inputs.max_images():
            raise ValueError("too many images (AI_VISION_MAX_IMAGES)")
        for image in images:
            image_inputs.recheck(image)
        last_user = next(
            (m for m in reversed(list(messages or [])) if m.get("role") == "user"), None
        )
        if last_user is None or not isinstance(last_user.get("content", ""), str):
            raise ValueError("images need a final user message with text content")
        return images

    def embed(
        self,
        purpose,
        texts,
        *,
        actor=None,
        workspace=None,
        prompt_version=None,
        context_report=None,
        on_usage=None,
        personal_data=False,
        budget_session="",
        only_provider=None,
        local_only=False,
        only_key_slot=None,
    ):
        """Embed a batch of texts. Same retry/fallback/accounting contract as
        `complete()` (ADR-003: embeddings are a gateway call like any other,
        one row per attempt, exactly one final row) -- including
        `personal_data`'s allowed-providers-only, fail-closed selection and
        the budget check, and Phase 19's L2/L3 (`local_only`), chains, hints
        and cooldowns. No streaming variant. `only_provider`: as for
        `complete()`."""
        deny_purpose_if_unattended(purpose)
        started = time.monotonic()
        base_report = self._base_report(context_report, personal_data, budget_session)
        base_report["item_count"] = len(texts)
        call = self._new_call(
            purpose=purpose,
            actor=actor,
            workspace=workspace,
            prompt_version=prompt_version,
            started=started,
            base_report=base_report,
            on_usage=on_usage,
        )
        call.key_slot_pin = self._key_slot_pin(only_provider, only_key_slot)
        self._prepare_metering(
            call, capability=ModelProvider.Capability.EMBEDDING, params={}, session=budget_session
        )
        call.input_tokens = metering.estimate_tokens(texts)
        local_only = bool(local_only) or routing.local_only_purpose(purpose)

        selection = {
            "capability": ModelProvider.Capability.EMBEDDING,
            "purpose": purpose,
            "personal_data": personal_data,
            "only_provider": only_provider,
            "skip_reason": self._skip_rule(call),
            "local_only": local_only,
            "call": call,
        }
        self._enforce_budget(
            call,
            capability=ModelProvider.Capability.EMBEDDING,
            personal_data=personal_data,
            units=0,
            session=budget_session,
            selection=selection,
        )
        providers = self._select_providers(**selection, skipped=call.summary)
        if not providers:
            raise self._no_provider_error(call, personal_data=personal_data, local_only=local_only)

        provider, result, reservation = self._attempt_loop(
            call, providers, lambda adapter: adapter.embed(texts, purpose=purpose)
        )
        usage = self._record(
            call,
            provider=provider,
            result=result,
            success=True,
            error_type="",
            is_final=True,
            reservation=reservation,
        )
        return EmbeddingGatewayResult(vectors=result.vectors, usage=usage)

    def transcribe(
        self,
        purpose,
        audio,
        *,
        content_type="",
        params=None,
        actor=None,
        workspace=None,
        prompt_version=None,
        context_report=None,
        on_usage=None,
        budget_session="",
        only_provider=None,
        only_key_slot=None,
    ):
        """Speech-to-text (MVP 12, Phase 6 D4/D5). Same single-door/
        per-attempt-rows/retry/fallback contract as `embed()` (ADR-003).
        `audio` is D3's 16 kHz mono PCM16 WAV as bytes -- held in memory
        only, never logged or stored; `params` may carry `language` (ISO
        639-1, empty = auto-detect). Always personal data (D5): only
        `personal_data_allowed` providers, no kwarg relaxes it. No
        streaming variant. `only_provider` pins the call to one row, as in
        `complete()` (Phase 6 closeout: the preflight voice checks) -- the
        personal-data filter still applies to the pinned row."""
        deny_purpose_if_unattended(purpose)
        params = dict(params or {})
        started = time.monotonic()
        base_report = self._base_report(context_report, True, budget_session)
        base_report["input_bytes"] = len(audio or b"")
        base_report["language"] = str(params.get("language") or "")
        seconds = wav_seconds_or_zero(audio)

        result, usage = self._run_audio(
            purpose=purpose,
            capability=ModelProvider.Capability.STT,
            adapter_call=lambda adapter: adapter.transcribe(
                audio, content_type=content_type, params=params, purpose=purpose
            ),
            units=seconds,
            actor=actor,
            workspace=workspace,
            prompt_version=prompt_version,
            base_report=base_report,
            started=started,
            on_usage=on_usage,
            budget_session=budget_session,
            only_provider=only_provider,
            only_key_slot=only_key_slot,
        )
        return TranscribeGatewayResult(
            text=result.text,
            usage=usage,
            audio_seconds=result.audio_seconds,
            language=getattr(result, "language", "") or base_report["language"],
        )

    def synthesize(
        self,
        purpose,
        text,
        *,
        params=None,
        actor=None,
        workspace=None,
        prompt_version=None,
        context_report=None,
        on_usage=None,
        budget_session="",
        only_provider=None,
        only_key_slot=None,
        preference=None,
        local_only=False,
    ):
        """Text-to-speech (MVP 12, Phase 6 D4/D5/A2). Same contract as
        `transcribe()`, personal data included. `params["language"]` selects
        the provider through `settings.VOICE_TTS_ROUTES` -- still only among
        eligible (active, keyed, `personal_data_allowed`) rows, never chosen
        by the client; voice and response format come from the route / the
        provider defaults (`settings.VOICE_TTS_PROVIDER_PARAMS`). No
        streaming variant. `only_provider` pins the call to one eligible row
        (no route, no fallback); the route's voice still applies when the
        pinned row is the routed one.

        `preference` (Phase 19 D8): the owner's voice choice for this
        language, `{"provider": <row name>, "voice": <voice id or "">}`,
        read by the caller from its own store (`voice.VoicePreference`).
        It is tried BEFORE the route (the order is preference, route, then
        the rest), and like the route it can only pick among eligible rows
        -- a preference never widens the set (L1-L3, the chain and
        `no_ceiling` apply first); an ineligible preference simply falls to
        the route (reason `preference:<lang>` when it serves). L2 applies to
        the resulting order as to any personal call: a local preferred voice
        is never followed by a cloud row. Its voice id is sent only to the
        preferred row (a voice id belongs to one provider). No preference =
        exactly today's route selection. `local_only`: L3, as in `complete()`."""
        deny_purpose_if_unattended(purpose)
        params = dict(params or {})
        started = time.monotonic()
        language = str(params.get("language") or "")
        base_report = self._base_report(context_report, True, budget_session)
        base_report["input_bytes"] = len((text or "").encode("utf-8"))
        base_report["language"] = language
        route = (getattr(settings, "VOICE_TTS_ROUTES", None) or {}).get(language) or {}
        if route.get("provider"):
            base_report["tts_route"] = route["provider"]
        preference = {
            "provider": str((preference or {}).get("provider") or "")[:100],
            "voice": str((preference or {}).get("voice") or "")[:64],
        }
        preferred = []
        if preference["provider"]:
            base_report["tts_preference"] = preference["provider"]
            reason = f"preference:{language}" if language else "preference"
            preferred.append((preference["provider"], reason[:50]))
        if route.get("provider"):
            preferred.append((route["provider"], f"route:{language}"[:50] if language else ""))

        result, usage = self._run_audio(
            purpose=purpose,
            capability=ModelProvider.Capability.TTS,
            adapter_call=lambda adapter: adapter.synthesize(
                text,
                params=self._tts_params(adapter.provider, params, route, preference),
                purpose=purpose,
            ),
            units=len(text or ""),
            actor=actor,
            workspace=workspace,
            prompt_version=prompt_version,
            base_report=base_report,
            started=started,
            on_usage=on_usage,
            budget_session=budget_session,
            preferred=preferred,
            only_provider=only_provider,
            only_key_slot=only_key_slot,
            local_only=local_only,
        )
        return SynthesizeGatewayResult(
            audio=result.audio,
            usage=usage,
            content_type=result.content_type,
            audio_seconds=result.audio_seconds,
        )

    def generate_image(
        self,
        purpose,
        prompt,
        *,
        params=None,
        actor=None,
        workspace=None,
        prompt_version=None,
        context_report=None,
        on_usage=None,
        personal_data=False,
        local_only=False,
        budget_session="",
        only_provider=None,
        only_key_slot=None,
        reference_image=None,
    ):
        """Image generation (Phase 19 D7, ADR-023). Same single-door
        contract as `embed()`: one row per attempt and exactly one final
        row, the budget entry check and a per-attempt reservation for every
        METERED attempt at its worst case (max(`price_per_image`,
        `ceiling_price_per_image`) x n), L1 (`personal_data`), L2 and L3
        (`local_only`, `AI_LOCAL_ONLY_PURPOSES`), chains, hints, cooldowns
        and key pools. `prompt` is the owner's own text, sent as is; it is
        never written to a row (only its length). `params["size"]` must be
        one of `IMAGE_SIZES`; `n` is 1 in v1.

        Every returned image is checked (`ai_core.images.inspect`: PNG/JPEG/
        WebP by signature, size cap, truncation, dimensions); a served
        attempt whose output fails the check is the call's final row with
        `error_type="invalid_output"` (its cost kept -- the provider was
        paid) and `GatewayError("invalid_output")` is raised: the bytes are
        dropped. An adapter's own refusal of a billed answer
        (`ImageAdapterResult.refusal`: URL-only, invalid base64, over the
        cap) follows the same rule. Never inside an unattended run (`deny_purpose_if_unattended`:
        no unattended context allows `image.generate`).

        `reference_image` (Phase 7b D6, ADR-027 decision 3): one
        `ai_core.vision.ImageAttachment` (re-checked; a failure is a
        `ValueError`, no row). Selection then keeps ONLY
        `supports_image_reference` rows; none -> `NoProviderAvailable`,
        `routing_reason="image_reference_required"`, never a text-only
        call. Every row records `context_report["reference_image"]` (type,
        dimensions, size, sha256 -- never the bytes); the reservation stays
        the row's per-image worst case."""
        deny_purpose_if_unattended(purpose)
        from ai_core import images as image_checks

        if reference_image is not None:
            image_inputs.recheck(reference_image)

        params = dict(params or {})
        count = int(params.get("n") or 1)
        if count != 1:
            raise ValueError("image generation supports n = 1 only (v1)")
        size = str(params.get("size") or getattr(settings, "IMAGE_DEFAULT_SIZE", "1024x1024"))
        image_checks.parse_size(size)
        params = {"size": size, "n": 1}
        started = time.monotonic()
        base_report = self._base_report(context_report, personal_data, budget_session)
        base_report["image_size"] = size
        base_report["image_count"] = 1
        base_report["prompt_chars"] = len(prompt or "")
        if reference_image is not None:
            base_report["reference_image"] = reference_image.describe()
        call = self._new_call(
            purpose=purpose,
            actor=actor,
            workspace=workspace,
            prompt_version=prompt_version,
            started=started,
            base_report=base_report,
            on_usage=on_usage,
        )
        call.key_slot_pin = self._key_slot_pin(only_provider, only_key_slot)
        self._prepare_metering(
            call, capability=ModelProvider.Capability.IMAGE, params={}, session=budget_session
        )
        call.units = 1
        local_only = bool(local_only) or routing.local_only_purpose(purpose)
        selection = {
            "capability": ModelProvider.Capability.IMAGE,
            "purpose": purpose,
            "personal_data": personal_data,
            "only_provider": only_provider,
            "skip_reason": self._skip_rule(call),
            "local_only": local_only,
            "call": call,
            "reference": reference_image is not None,
        }
        self._enforce_budget(
            call,
            capability=ModelProvider.Capability.IMAGE,
            personal_data=personal_data,
            units=1,
            session=budget_session,
            selection=selection,
        )
        providers = self._select_providers(**selection, skipped=call.summary)
        if not providers:
            raise self._no_provider_error(
                call,
                personal_data=personal_data,
                local_only=local_only,
                reference=reference_image is not None,
            )

        # The reference is passed only when set, so every adapter (and test
        # double) without the keyword keeps working for a text-only call.
        extra = {"reference_image": reference_image} if reference_image is not None else {}
        provider, result, reservation = self._attempt_loop(
            call,
            providers,
            lambda adapter: adapter.generate_image(
                prompt, params=dict(params), purpose=purpose, **extra
            ),
        )
        cost, cost_source = self._image_cost(provider, result, 1)
        checked = []
        failure = ""
        raw_images = list(getattr(result, "images", None) or [])
        refusal = str(getattr(result, "refusal", "") or "")
        if refusal:
            # The adapter refused a billed answer (URL-only, invalid base64,
            # over the cap): the same terminal, cost-keeping rule as below.
            failure = refusal[:40]
        elif len(raw_images) != 1:
            failure = "count"
        else:
            try:
                checked = [(bytes(raw), image_checks.inspect(raw)) for raw in raw_images]
            except image_checks.InvalidImage as exc:
                failure = exc.reason
        extra = {"cost_source": cost_source}
        if failure:
            extra["invalid_output"] = failure
            call.summary.append({"provider": provider.name, "invalid_output": failure})
            self._record(
                call,
                provider=provider,
                result=result,
                success=False,
                error_type="invalid_output",
                is_final=True,
                reservation=reservation,
                cost=cost,
                extra_report=extra,
            )
            raise GatewayError("invalid_output", retryable=False)
        extra["images"] = [
            {"content_type": info.content_type, "width": info.width, "height": info.height}
            for _, info in checked
        ]
        usage = self._record(
            call,
            provider=provider,
            result=result,
            success=True,
            error_type="",
            is_final=True,
            reservation=reservation,
            cost=cost,
            extra_report=extra,
        )
        return ImageGatewayResult(images=checked, usage=usage)

    @staticmethod
    def _image_cost(provider, result, count):
        """`(cost, cost_source)` of one image attempt: the provider-reported
        cost (`"provider"`), else the row's `price_per_image` x n
        (`"configured_price"`, corrected later when a generation id came
        back), `"free"` when that is 0."""
        reported = getattr(result, "reported_cost", None)
        if isinstance(reported, Decimal):
            return reported.quantize(_COST_PRECISION), "provider"
        cost = (Decimal(provider.price_per_image or 0) * Decimal(count)).quantize(_COST_PRECISION)
        return cost, ("configured_price" if cost > 0 or metering.is_metered(provider) else "free")

    @staticmethod
    def _tts_params(provider, params, route, preference=None):
        """Effective TTS params for one provider: the global default voice
        < the caller's params < the provider's own defaults
        (`VOICE_TTS_PROVIDER_PARAMS[name]`) < the language route, when this
        provider is the routed one < the owner's preferred voice id (Phase
        19 D8), when this provider is the preferred one. A voice id belongs
        to one provider, so a fallback provider never receives the route's
        or the preference's voice."""
        effective = {
            "voice": getattr(settings, "VOICE_TTS_VOICE", ""),
            "response_format": "wav",
        }
        effective.update(params)
        provider_defaults = (getattr(settings, "VOICE_TTS_PROVIDER_PARAMS", None) or {}).get(
            provider.name, {}
        )
        effective.update({k: v for k, v in provider_defaults.items() if v})
        if route.get("provider") == provider.name:
            effective.update({k: route[k] for k in _TTS_PARAM_KEYS if route.get(k)})
        preference = preference or {}
        if preference.get("provider") == provider.name and preference.get("voice"):
            effective["voice"] = preference["voice"]
        return effective

    def _run_audio(
        self,
        *,
        purpose,
        capability,
        adapter_call,
        units,
        actor,
        workspace,
        prompt_version,
        base_report,
        started,
        on_usage,
        budget_session="",
        preferred="",
        preferred_reason="",
        only_provider=None,
        only_key_slot=None,
        local_only=False,
    ):
        """Shared STT/TTS execution: budget check, then provider selection
        (personal-data providers only, D5 -- unconditionally), retry/fallback
        with one row per attempt and exactly one final row, mirroring
        `embed()`'s non-streaming shape. `adapter_call(adapter)` performs the
        one provider call and returns a Transcribe/Synthesize AdapterResult
        carrying `audio_seconds` -- recorded in the FINAL row's
        context_report only, so a fallback never doubles the seconds.
        `units` is the call's billable quantity known before the call --
        input seconds (STT) or characters (TTS) -- used for the pre-call
        budget estimate and the configured-price cost."""
        call = self._new_call(
            purpose=purpose,
            actor=actor,
            workspace=workspace,
            prompt_version=prompt_version,
            started=started,
            base_report=base_report,
            on_usage=on_usage,
        )
        call.key_slot_pin = self._key_slot_pin(only_provider, only_key_slot)
        self._prepare_metering(call, capability=capability, params={}, session=budget_session)
        call.units = units
        local_only = bool(local_only) or routing.local_only_purpose(purpose)
        selection = {
            "capability": capability,
            "purpose": purpose,
            "personal_data": True,
            "preferred": preferred,
            "preferred_reason": preferred_reason,
            "only_provider": only_provider,
            "local_only": local_only,
            "call": call,
        }
        self._enforce_budget(
            call,
            capability=capability,
            personal_data=True,
            units=units,
            session=budget_session,
            selection=selection,
        )
        providers = self._select_providers(**selection, skipped=call.summary)
        if not providers:
            raise self._no_provider_error(call, personal_data=True, local_only=local_only)

        provider, result, reservation = self._attempt_loop(call, providers, adapter_call)
        cost, cost_source = self._audio_cost(provider, capability, result, units)
        usage = self._record(
            call,
            provider=provider,
            result=result,
            success=True,
            error_type="",
            is_final=True,
            reservation=reservation,
            cost=cost,
            extra_report={
                "audio_seconds": getattr(result, "audio_seconds", 0.0),
                "cost_source": cost_source,
            },
        )
        return result, usage

    @classmethod
    def _audio_cost(cls, provider, capability, result, units):
        """`(cost, cost_source)` for one successful audio call (A3): the
        provider-reported cost when the response carried one
        (`"provider"`), else the row's configured per-second (STT) /
        per-million-characters (TTS) price plus any token price
        (`"configured_price"`), `"free"` when that is 0."""
        reported = getattr(result, "reported_cost", None)
        if reported is not None:
            return Decimal(reported).quantize(_COST_PRECISION), "provider"
        cost = cls._estimate_cost(provider, result.input_tokens, result.output_tokens)
        cost += cls._audio_unit_cost(provider, capability, units, result)
        cost = cost.quantize(_COST_PRECISION)
        return cost, ("configured_price" if cost > 0 else "free")

    @staticmethod
    def _audio_unit_cost(provider, capability, units, result=None):
        if capability == ModelProvider.Capability.STT:
            seconds = getattr(result, "audio_seconds", 0.0) if result is not None else units
            return Decimal(str(seconds or units or 0)) * provider.price_per_audio_second
        if capability == ModelProvider.Capability.TTS:
            return Decimal(int(units or 0)) * provider.price_per_mchar / _MTOK
        return Decimal("0")

    @staticmethod
    def _schedule_cost_correction(usage_id, using="default"):
        """A1/A3: the response carried no cost, so the row holds the
        configured-price estimate; a Celery task replaces it with the
        provider's generation-lookup figure once the transaction commits.
        Best effort -- a broker outage leaves the estimate in place.
        `using`: the connection that wrote the row (Phase 19 D4: a metered
        row is committed on the reservation alias, in autocommit, so the
        task is enqueued at once rather than with the caller's commit)."""

        def enqueue():
            # Inside an unattended run (a proactive run, an approved flow)
            # task dispatch is refused by design (ADR-016/019); the row
            # keeps its configured-price estimate instead of tripping the
            # publish guard.
            if unattended_current() is not None:
                return
            try:
                from ai_core.tasks import correct_usage_cost

                correct_usage_cost.delay(usage_id)
            except Exception:  # noqa: BLE001 -- accounting already holds an estimate
                logger.warning("ai_core: could not enqueue cost correction for usage %s", usage_id)

        if using == "default":
            transaction.on_commit(enqueue)
        else:
            transaction.on_commit(enqueue, using=using)

    def has_eligible_provider(self, **kwargs):
        """Pre-flight (D5, Phase 5 branch 4): would a call with these
        arguments find a provider? `provider_gap` (same arguments) says why
        not."""
        return self.provider_gap(**kwargs) is None

    def provider_gap(
        self,
        *,
        purpose,
        personal_data=False,
        capability=ModelProvider.Capability.CHAT,
        local_only=False,
        vision=False,
        reference=False,
        params=None,
    ):
        """None when a call with these arguments would find a provider, else
        the `routing_reason` its `NoProviderAvailable` would carry ("" when no
        filter explains it; Phase 22 D6). The same selection `complete()` runs --
        including the `personal_data` filter -- but no LLM call is made and
        no `ModelUsage` row is written (nothing was attempted). A connector
        read that must not happen without an allowed provider asks this
        first. Audio capabilities are always personal data (Phase 6 D5).
        Phase 19 D3: a metered row without a ceiling does not count for a
        budgeted purpose (as in the call itself; `params` are the caller's).
        Phase 19 D5/D6: L3 (`local_only` or `AI_LOCAL_ONLY_PURPOSES`), the
        purpose's chain and cooldowns apply as in the call. Phase 7b D5/D6:
        `vision=True` (a `complete(images=...)` call) counts only
        `supports_vision` rows, `reference=True` (with `capability=image`, a
        `generate_image(reference_image=...)` call) only
        `supports_image_reference` rows."""
        probe = _Call(
            purpose=purpose,
            actor=None,
            workspace=None,
            prompt_version=None,
            started=0,
            base_report={},
            on_usage=None,
        )
        self._prepare_metering(probe, capability=capability, params=params, session="")
        personal_data = personal_data or capability in _AUDIO_CAPABILITIES
        local_only = bool(local_only) or routing.local_only_purpose(purpose)
        if self._select_providers(
            capability=capability,
            purpose=purpose,
            personal_data=personal_data,
            skip_reason=self._skip_rule(probe),
            local_only=local_only,
            call=probe,
            vision=vision,
            reference=reference,
        ):
            return None
        return self._no_provider_reason(
            probe,
            personal_data=personal_data,
            local_only=local_only,
            vision=vision,
            reference=reference,
        )

    def eligible_providers(
        self,
        *,
        purpose,
        capability=ModelProvider.Capability.CHAT,
        personal_data=False,
        local_only=False,
    ):
        """Phase 19 D8: every row a call with these arguments could use --
        not just the primary + fallback cut: L1 (audio is always personal
        data), L3 (`local_only` or `AI_LOCAL_ONLY_PURPOSES`), the D3
        `no_ceiling` rule for a budgeted purpose and, for a chained purpose,
        the chain's rows only. By priority; each row carries
        `_effective_locality`. Cooldowns are ignored (a cooling row is still
        a choice). No model call, no `ModelUsage` row. The voice catalogue
        offers exactly these rows, so an owner's choice is always one the
        gateway could admit (it still re-checks at the call)."""
        probe = _Call(
            purpose=purpose,
            actor=None,
            workspace=None,
            prompt_version=None,
            started=0,
            base_report={},
            on_usage=None,
        )
        self._prepare_metering(probe, capability=capability, params={}, session="")
        rows = self._eligible_providers(
            capability=capability,
            purpose=purpose,
            personal_data=personal_data or capability in _AUDIO_CAPABILITIES,
        )
        if local_only or routing.local_only_purpose(purpose):
            rows = [p for p in rows if p._effective_locality == LOCAL]
        skip = self._skip_rule(probe)
        if skip is not None:
            rows = [p for p in rows if not skip(p)]
        chain = routing.chain_for(purpose)
        if chain:
            rows = [p for p in rows if p.name in set(chain)]
        return rows

    @staticmethod
    def _key_slot_pin(only_provider, only_key_slot):
        """Phase 19 D6: a key-slot pin names a slot of the PINNED row, so it
        needs `only_provider`; None = no pin."""
        if only_key_slot is None:
            return None
        if only_provider is None:
            raise ValueError("only_key_slot requires only_provider")
        slot = int(only_key_slot)
        if not 0 <= slot < pools.MAX_POOL_SLOTS:
            raise ValueError("only_key_slot is out of range")
        return slot

    # --- metering (Phase 19 D3/D4) ---

    @staticmethod
    def _prepare_metering(call, *, capability, params, session):
        call.capability = capability
        call.params = dict(params or {})
        call.session = str(session or "")[:64]
        call.budgets = budgets.budgets_for(call.purpose)

    @staticmethod
    def _skip_rule(call):
        """For a purpose an active AIBudget covers: the D3 "no ceiling, no
        budgeted call" filter (chat/embedding rows only; audio unchanged).
        None when no budget covers the purpose."""
        if not call.budgets or call.capability in _AUDIO_CAPABILITIES:
            return None
        return lambda provider: metering.unbudgetable_reason(
            provider, capability=call.capability, params=call.params
        )

    def _attempt_estimate(self, call, provider):
        """Worst-case USD of ONE attempt on `provider` (D4; D7: images)."""
        if call.capability == ModelProvider.Capability.IMAGE:
            return metering.image_estimate(provider, call.units or 1)
        if call.capability in _AUDIO_CAPABILITIES:
            return self._audio_unit_cost(provider, call.capability, call.units).quantize(
                _COST_PRECISION
            )
        return metering.token_estimate(
            provider,
            capability=call.capability,
            input_tokens=call.input_tokens,
            params=call.params,
        )

    def _reserve(self, call, provider):
        """D4: reserve a METERED attempt on the reservation alias before the
        network -- its own committed `in_flight` row at its worst-case
        estimate, checked against every covering budget (the call's earlier
        attempts included: they are committed rows). Returns None for an
        unmetered attempt (no lock; written on `default` after the call, as
        before). Raises `_AttemptSkipped` when a cap refuses it
        (`budget:<name>`) or the reservation step is unavailable
        (`reservation` / `budget_unavailable`) -- that attempt is NOT sent."""
        if not metering.is_metered(provider):
            return None
        estimate = self._attempt_estimate(call, provider)
        attempt = call.count + 1
        report = self._row_report(call, provider)
        report["reserved_estimate_usd"] = str(estimate)
        user = call.actor if getattr(call.actor, "is_authenticated", False) else None
        fields = {
            "workspace_id": getattr(call.workspace, "pk", None),
            "user_id": getattr(user, "pk", None),
            "provider_id": provider.pk,
            "prompt_version_id": getattr(call.prompt_version, "pk", None),
            "purpose": call.purpose,
            "request_id": get_request_id() or "",
            "backend": self.backend,
            "routing_reason": getattr(provider, "_routing_reason", ""),
            "context_report": report,
            "call_id": call.call_id,
            "attempt": attempt,
        }
        db = reservations.alias()
        fallback = False
        try:
            row, refusal = reservations.reserve(
                budget_rows=call.budgets, estimate=estimate, session=call.session, fields=fields
            )
        except reservations.ReservationUnavailable as exc:
            if call.budgets:
                raise _AttemptSkipped({"provider": provider.name, "skipped": exc.reason}) from exc
            # No budget covers the purpose, so there is no cap to protect:
            # rather than skip the attempt (e.g. the row's workspace/user is
            # still uncommitted inside the caller's atomic block, invisible
            # to the alias's connection), write it on `default`.
            row, refusal, db = self._reserve_unbudgeted(provider, fields, estimate)
            fallback = True
        if refusal is not None:
            raise _AttemptSkipped(
                {"provider": provider.name, "skipped": f"budget:{refusal.budget}"},
                refusal=refusal,
            )
        call.count = attempt
        return _Reservation(row=row, estimate=estimate, db=db, unbudgeted_fallback=fallback)

    @staticmethod
    def _reserve_unbudgeted(provider, fields, estimate):
        """The unbudgeted fallback of `_reserve`: the `in_flight` row on
        `default` (in a savepoint), marked `reservation_db="default"`."""
        fields = dict(fields)
        fields["context_report"] = {**fields["context_report"], "reservation_db": "default"}
        try:
            row = reservations.reserve_unbudgeted(estimate=estimate, fields=fields)
        except reservations.ReservationUnavailable as exc:
            raise _AttemptSkipped({"provider": provider.name, "skipped": exc.reason}) from exc
        # Content-free: a caller rollback would now drop this attempt's
        # usage row (a spend-reporting gap, never a budget bypass).
        logger.warning(
            "ai_core: metered attempt for unbudgeted purpose %s reserved on default "
            "(reservation alias unavailable); a caller rollback drops its usage row",
            fields.get("purpose", ""),
        )
        return row, None, "default"

    def _abandon(self, call, provider, reservation):
        """An attempt interrupted by a BaseException (worker shutdown, a
        soft time limit): close its reservation so it is not left
        `in_flight` -- best effort; the stale-attempt beat is the backstop."""
        if reservation is None:
            return
        try:
            self._record(
                call,
                provider=provider,
                result=None,
                success=False,
                error_type="unknown",
                is_final=False,
                reservation=reservation,
            )
        except Exception:  # noqa: BLE001 -- the original exception wins
            logger.warning("ai_core: could not close an interrupted reservation")

    def _raise_failure(self, call, failure):
        """No attempt was served. With an attempt row, the last one becomes
        final and the last adapter error is raised (as before). Without any
        (every candidate was skipped before the network): one final row on
        `default` -- `budget_exceeded` (a cap refused, `BudgetExceeded`) or
        `reservation_unavailable` (fail closed, `GatewayError`)."""
        if call.last_row is not None:
            self._finalize_failure(call)
            last_error = failure.last_error
            raise GatewayError(
                last_error.error_type if last_error else "unknown",
                retryable=last_error.retryable if last_error else False,
                reason=last_error.reason if last_error else "",
            )
        if failure.refusal is not None:
            refusal = failure.refusal
            self._record(
                call,
                provider=None,
                result=None,
                success=False,
                error_type="budget_exceeded",
                is_final=True,
                routing_reason=f"budget:{refusal.budget}:{refusal.window}"[:50],
                extra_report={"budget": refusal.report()},
            )
            raise BudgetExceeded(refusal.budget, refusal.window)
        if failure.cooling and not failure.unavailable:
            # Phase 19 D6: every candidate was a pool whose usable key slots
            # all cool after 429s / auth errors -- nothing was sent.
            self._record(
                call,
                provider=None,
                result=None,
                success=False,
                error_type="rate_limit",
                is_final=True,
                routing_reason="keys_cooling",
            )
            raise GatewayError("rate_limit", retryable=True)
        self._record(
            call,
            provider=None,
            result=None,
            success=False,
            error_type="reservation_unavailable",
            is_final=True,
        )
        raise GatewayError("reservation_unavailable", retryable=True)

    # --- provider selection ---

    @staticmethod
    def _eligible_providers(*, capability, purpose, personal_data, vision=False, reference=False):
        """Active providers of `capability` that could serve a call right
        now, by priority: fake only behind `AI_FAKE_PROVIDER`, real ones
        only when their key env var is set, and -- with `personal_data` --
        only rows that may receive it (`upstreams.personal_data_gap`: the
        `personal_data_allowed` flag and, for an OpenRouter row, Phase 23 D2's
        no-retention rule). Inactive (`is_active=False`)
        rows, e.g. the seeded-disabled OpenRouter audio rows, never
        appear.

        Phase 23 D13: a row limited to some purposes (`allowed_purposes`,
        `ai_core.purposes.serves`) appears for those only. Every selection,
        pin and probe starts from this list, before any ordering, so the row
        is neither primary nor fallback for another purpose -- nor the local
        primary whose presence would drop the cloud rows (L2).

        Phase 19 D3: each row is annotated with its `effective_locality()`
        for THIS call (`_effective_locality`) -- the host re-check runs on
        the rows fetched here, every call, for pins and normal selection
        alike -- and the row's attempt records it (`context_report
        ["locality"]`)."""
        eligible = []
        for provider in ModelProvider.objects.filter(
            is_active=True, capability=capability
        ).order_by("priority", "name"):
            if not purposes.serves(provider, purpose):
                continue
            if provider.provider_type == ModelProvider.ProviderType.FAKE:
                if getattr(settings, "AI_FAKE_PROVIDER", False):
                    eligible.append(provider)
            elif pools.has_key(provider):
                # Phase 19 D6: keyed when ANY usable pool slot's env var is
                # set (slot 0 alone for a row without a pool, as before).
                eligible.append(provider)
        if personal_data:
            # Phase 23 D2: the flag alone is not enough for an OpenRouter row.
            eligible = [p for p in eligible if may_receive_personal_data(p)]
        # Phase 7b D5/D6: a call carrying pictures reaches only rows flagged
        # for them -- read from the rows fetched here, every call.
        if vision:
            eligible = [p for p in eligible if p.supports_vision]
        if reference:
            eligible = [p for p in eligible if p.supports_image_reference]
        for provider in eligible:
            provider._effective_locality = effective_locality(provider)
        return eligible

    def _enforce_budget(self, call, *, capability, personal_data, units, session, selection=None):
        """A3: refuse BEFORE the attempts when a covering `AIBudget` cap is
        spent or this call's worst-case estimate would break it. The
        estimate is the dearest candidate's price for `units` (audio); a
        call whose every candidate is unpriced (local) is never refused, and
        the catch-all total never refuses one whose first candidate is free
        (`budgets.find_refusal`). A refusal writes one final
        `budget_exceeded` row (provider None, cost 0) and raises
        `BudgetExceeded`.

        Phase 19 D6: the candidates are the ones this call's selection
        (`selection`, the `_select_providers` arguments: chain, L1-L3,
        cooldowns, the cut; the `no_ceiling` filter excepted) would try --
        so a priced row outside the purpose's chain no longer makes an
        all-local chain "priced". Nothing is written to the attempts
        summary by this probe."""
        if not budgets.budgets_for(call.purpose):
            return
        if selection is not None:
            # The D3 ceiling filter stays out of this probe (as in 1b): a
            # priced row skipped as `no_ceiling` still makes a spent window
            # refuse, rather than turning the refusal into `no_provider`.
            probe = {**selection, "skip_reason": None}
            candidates = self._select_providers(**probe, skipped=None)
        else:
            candidates = self._eligible_providers(
                capability=capability, purpose=call.purpose, personal_data=personal_data
            )
        # Phase 23 D3: is the row that will be tried first free (local or fake)?
        free_first = bool(candidates) and not metering.is_metered(candidates[0])
        priced = any(p.is_priced for p in candidates)
        estimate = Decimal("0")
        if capability in _AUDIO_CAPABILITIES and units:
            estimate = max(
                (self._audio_unit_cost(p, capability, units) for p in candidates),
                default=Decimal("0"),
            ).quantize(_COST_PRECISION)
        # Phase 19 D7: images take no entry estimate (like chat): a spent
        # window refuses here, and the per-attempt reservation is the binding
        # check, so a cloud row that would not fit falls through to a local one.
        refusal = budgets.find_refusal(
            call.purpose,
            estimate=estimate,
            priced=priced,
            session=session,
            free_first=free_first,
        )
        if refusal is None:
            return
        self._record(
            call,
            provider=None,
            result=None,
            success=False,
            error_type="budget_exceeded",
            is_final=True,
            routing_reason=f"budget:{refusal.budget}:{refusal.window}"[:50],
            extra_report={"budget": refusal.report()},
        )
        raise BudgetExceeded(refusal.budget, refusal.window)

    def _select_providers(
        self,
        *,
        capability=ModelProvider.Capability.CHAT,
        purpose="",
        personal_data=False,
        preferred="",
        preferred_reason="",
        only_provider=None,
        skip_reason=None,
        skipped=None,
        local_only=False,
        call=None,
        apply_cooldown=True,
        vision=False,
        reference=False,
    ):
        """Active providers of the given capability, by priority; fake only
        behind the flag, real ones only when their key env var is actually
        set. Primary + one fallback -- or, for a purpose with a chain, the
        chain's eligible rows in order.

        `personal_data=True` (D5, L1) drops every provider without
        `personal_data_allowed` BEFORE tier ordering and the primary +
        fallback cut, so neither the primary nor the fallback can be a
        non-allowed provider; an empty result is the caller's fail-closed
        `NoProviderAvailable`. The flag is read from the rows fetched here,
        on every call -- a provider flipped off takes effect on the very
        next call, no cache.

        `local_only=True` (Phase 19 L3): only (effectively) local rows,
        primary included -- pins too; empty = fail closed.

        L2 (Phase 19 D5, personal-data calls only): once the would-be
        primary -- the first row of the chain / route / tier / hint order,
        decided BEFORE cooldowns -- is (effectively) local, every candidate
        must be local; cloud rows are dropped (`{"provider", "skipped":
        "cloud_after_local"}` in the attempts summary) before cooldowns and
        before the primary + one cut, so a cooling local primary never
        promotes a cloud row and a later local row is kept as the fallback.
        A cloud primary is followed exactly as before (L1 only). The
        declared behaviour change: a personal call whose order is local ->
        cloud loses that fallback.

        All candidates cooling (chained/hinted purposes): a non-personal,
        non-local-only call fails open -- the cooling rows are tried anyway,
        reason `all_cooling`; a personal or local-only call fails closed
        (`call.all_cooling`, the no-provider row's reason `all_cooling`).

        Tier routing skeleton (phase 0, §J): if `purpose` maps to a tier in
        `settings.AI_PURPOSE_TIERS` and that tier has eligible providers
        (`ModelTier` rows), those are ordered first; everything else keeps
        priority order behind them. With no tier configuration the result
        is byte-for-byte the old priority order. Each selected provider is
        annotated with an in-memory `_routing_reason`, persisted onto its
        attempt rows by `_record` — the single usage writer.

        Chains and hints (Phase 19 D6): a purpose in
        `settings.AI_ROUTING_CHAINS` takes the chain's rows, in the chain's
        order, filtered by eligibility -- every one is a candidate (the
        whole chain is walked, not the primary + one cut), reason
        `chain:<i>` (its index in the configured chain). A purpose without
        a chain but with a hint (`settings.AI_ROUTING_HINTS`) orders its
        candidates inside the tier-first ordering (`cost`: unmetered first,
        then cheapest worst-case estimate; `latency`: lowest 24 h p50 of
        successful attempts with >= 5 samples, then the rest by priority;
        `quality`: strong > mid > cheap tier, then priority), primary reason
        `hint:<kind>`, still primary + one fallback. Both skip a provider
        cooling down after repeated failures (`skipped:cooldown`) unless
        `apply_cooldown` is False (preflight's "which purposes does a row
        serve" view). A purpose with neither keeps today's selection
        exactly (L2's declared case aside); a hint never adds a provider
        eligibility removed.

        `preferred` (Phase 6 A2, TTS language routes): a provider name moved
        to the front IF it is already eligible (reason `preferred_reason`,
        e.g. "route:tr"); an ineligible routed provider -- inactive,
        keyless or not personal-data-allowed -- is simply skipped, so a
        route can never widen the eligible set. With a chain the route moves
        to the front of the chain's eligible rows only. Phase 19 D8:
        `preferred` may also be an ordered list of `(name, reason)` pairs
        (the owner's voice preference, then the route); the eligible ones
        move to the front in that order, the first one's reason is the
        primary's.

        `only_provider` (Phase 5 closeout): selection is pinned to that one
        eligible row, with no fallback (reason "pinned"); L1 and L3 still
        apply, cooldowns do not.

        `skip_reason` (Phase 19 D3, budgeted purposes only): a row it names a
        reason for (`no_ceiling`) is ineligible -- removed before every
        ordering and the cut, pins included -- and listed in `skipped` as
        `{"provider": name, "skipped": reason}` (the attempts summary).

        A row limited to other purposes (`allowed_purposes`, Phase 23 D13)
        is removed first of all, pins included.

        `vision` / `reference` (Phase 7b D5/D6): only `supports_vision` /
        `supports_image_reference` rows, removed with L1 before everything
        else -- so neither a primary nor any fallback lacks the flag."""
        eligible = self._eligible_providers(
            capability=capability,
            purpose=purpose,
            personal_data=personal_data,
            vision=vision,
            reference=reference,
        )
        if local_only:
            eligible = [p for p in eligible if p._effective_locality == LOCAL]
        if only_provider is not None:
            eligible = [p for p in eligible if p.name == only_provider]
        if skip_reason is not None:
            kept = []
            for provider in eligible:
                reason = skip_reason(provider)
                if reason:
                    if skipped is not None:
                        skipped.append({"provider": provider.name, "skipped": reason})
                else:
                    kept.append(provider)
            eligible = kept
        if only_provider is not None:
            # Phase 5 closeout pin (`manage.py preflight`): that one row or
            # nothing -- no route, tier, chain or fallback can widen it.
            for provider in eligible:
                provider._routing_reason = "pinned"
            return eligible[:1]

        if call is not None:
            call.all_cooling = False
        chain = routing.chain_for(purpose)
        hint = "" if chain else routing.hint_for(purpose)
        only_one = len(eligible) == 1

        # 1. The full order, before L2 and cooldowns: chain, else route,
        #    else tier-first (+ hint). Reasons are set on the chain's rows
        #    here; the others get theirs after the cut.
        primary_reason = "priority"
        routed_first = False
        if chain:
            ordered = self._chain_order(eligible, chain, preferred, preferred_reason)
        else:
            picked = self._preferred_rows(eligible, preferred, preferred_reason)
            if picked:
                front = {p.name for p, _ in picked}
                ordered = [p for p, _ in picked] + [p for p in eligible if p.name not in front]
                primary_reason = picked[0][1] or "route"
                routed_first = True
            else:
                ordered, primary_reason = self._tier_hint_order(
                    eligible, purpose, hint, capability, call
                )

        # 2. L2 on that order, BEFORE cooldowns and the cut: a local
        #    would-be primary keeps the call local even while it cools down
        #    (no cloud row is promoted into its place), and a later local row
        #    is not lost to the primary + one cut.
        if personal_data:
            ordered, dropped = routing.drop_cloud_after_local(ordered)
            if skipped is not None:
                for provider in dropped:
                    skipped.append({"provider": provider.name, "skipped": "cloud_after_local"})

        # 3. Cooldowns (chained/hinted purposes only).
        all_cooling = False
        if (chain or hint) and apply_cooldown and ordered:
            cooling = routing.cooling_ids(p.pk for p in ordered)
            if cooling:
                remaining = [p for p in ordered if p.pk not in cooling]
                if remaining or personal_data or local_only:
                    # Personal/local-only calls never fail open: with every
                    # remaining (L1-L3-filtered) row cooling, fail closed.
                    if skipped is not None:
                        for provider in ordered:
                            if provider.pk in cooling:
                                skipped.append({"provider": provider.name, "skipped": "cooldown"})
                    if not remaining and call is not None:
                        call.all_cooling = True
                    ordered = remaining
                else:
                    # Non-personal, every candidate cooling: fail open --
                    # try them anyway rather than refuse the call.
                    all_cooling = True

        # 4. The cut and the reasons.
        if chain:
            selected = ordered
        else:
            selected = ordered[:2]
            for position, provider in enumerate(selected):
                if position:
                    provider._routing_reason = f"fallback:{position}"
                elif only_one and not routed_first:
                    provider._routing_reason = "only_provider"
                else:
                    provider._routing_reason = primary_reason
        if all_cooling:
            for provider in selected:
                provider._routing_reason = "all_cooling"
        return selected

    def _tier_hint_order(self, eligible, purpose, hint, capability, call):
        """Tier members first (then priority), each group sorted by `hint`
        when one is set. Returns `(ordered, primary_reason)`."""
        tier_name = (getattr(settings, "AI_PURPOSE_TIERS", None) or {}).get(purpose, "")
        primary_reason = "priority"
        in_tier_count = 0
        ordered = list(eligible)
        if tier_name:
            from ai_core.models import ModelTier

            tier_provider_ids = set(
                ModelTier.objects.filter(tier=tier_name).values_list("provider_id", flat=True)
            )
            in_tier = [p for p in ordered if p.id in tier_provider_ids]
            if in_tier:
                ordered = in_tier + [p for p in ordered if p.id not in tier_provider_ids]
                primary_reason = f"tier:{tier_name}"
                in_tier_count = len(in_tier)
        if hint:
            # Inside the tier-first ordering: each group sorted on its own.
            ordered = self._hint_order(
                ordered[:in_tier_count], hint, capability, call
            ) + self._hint_order(ordered[in_tier_count:], hint, capability, call)
            primary_reason = f"hint:{hint}"
        return ordered, primary_reason

    @staticmethod
    def _preferred_rows(rows, preferred, preferred_reason=""):
        """`[(row, reason), ...]`: the preferred rows present in `rows`, in
        preference order, each once. `preferred` is one name (with
        `preferred_reason`) or, Phase 19 D8, an ordered list of `(name,
        reason)` pairs -- the owner's voice preference, then the language
        route. A name absent from `rows` (ineligible) is skipped, so a
        preference or route can never widen the set."""
        if isinstance(preferred, str):
            pairs = [(preferred, preferred_reason)]
        else:
            pairs = list(preferred or ())
        by_name = {p.name: p for p in rows}
        picked, seen = [], set()
        for name, reason in pairs:
            if name and name in by_name and name not in seen:
                seen.add(name)
                picked.append((by_name[name], reason))
        return picked

    @classmethod
    def _chain_order(cls, eligible, chain, preferred, preferred_reason):
        by_name = {p.name: p for p in eligible}
        selected = []
        for index, name in enumerate(chain):
            provider = by_name.get(name)
            if provider is not None:
                provider._routing_reason = f"chain:{index}"
                selected.append(provider)
        picked = cls._preferred_rows(selected, preferred, preferred_reason)
        if picked:
            picked[0][0]._routing_reason = picked[0][1] or "route"
            front = {p.name for p, _ in picked}
            selected = [p for p, _ in picked] + [p for p in selected if p.name not in front]
        return selected

    def _hint_order(self, providers, hint, capability, call):
        """`providers` sorted by `hint` (stable: ties keep priority order)."""
        if len(providers) < 2:
            return list(providers)
        if hint == "cost":
            probe = call or self._probe_call(capability)
            return sorted(providers, key=lambda p: self._cost_key(probe, p))
        if hint == "latency":
            p50 = routing.latency_p50([p.pk for p in providers])
            measured = sorted((p for p in providers if p.pk in p50), key=lambda p: p50[p.pk])
            return measured + [p for p in providers if p.pk not in p50]
        if hint == "quality":
            from ai_core.models import ModelTier

            fallback = len(routing.QUALITY_RANK)
            rank = {}
            for provider_id, tier in ModelTier.objects.filter(
                provider_id__in=[p.pk for p in providers]
            ).values_list("provider_id", "tier"):
                value = routing.QUALITY_RANK.get(tier, fallback)
                rank[provider_id] = min(rank.get(provider_id, value), value)
            return sorted(providers, key=lambda p: rank.get(p.pk, fallback))
        return list(providers)

    def _cost_key(self, call, provider):
        """The `cost` hint's sort key: unmetered rows first (they cost
        nothing), then the cheapest worst-case estimate of one attempt; a
        metered row whose worst case is unknown (no price and no ceiling,
        or no output cap) sorts last."""
        if not metering.is_metered(provider):
            return (0, Decimal("0"))
        if call.capability == ModelProvider.Capability.IMAGE:
            if not metering.has_price_or_ceiling(provider):
                return (2, Decimal("0"))
        elif call.capability not in _AUDIO_CAPABILITIES:
            unknown_cap = (
                call.capability == ModelProvider.Capability.CHAT
                and effective_max_output_tokens(provider, call.params) is None
            )
            if unknown_cap or not metering.has_price_or_ceiling(provider):
                return (2, Decimal("0"))
        return (1, self._attempt_estimate(call, provider))

    @staticmethod
    def _probe_call(capability):
        probe = _Call(
            purpose="",
            actor=None,
            workspace=None,
            prompt_version=None,
            started=0,
            base_report={},
            on_usage=None,
        )
        probe.capability = capability
        return probe

    # --- attempts ---

    def _attempt_loop(self, call, providers, adapter_call):
        """Try `adapter_call(adapter)` on each provider in order, each up to
        `max_retries + 1` times with backoff on retryable errors. Every
        failed adapter request is written at once as its own non-final
        attempt row. Returns `(provider, result, reservation)` of the first
        success (the caller writes that FINAL row, onto the reservation's
        row when the attempt was metered); on total failure
        `_raise_failure` writes/promotes the final row and raises.

        Phase 19 D4: before every METERED adapter request the attempt is
        reserved (`_reserve`); a refused or unreservable candidate is
        skipped without a request (`skipped:budget:<name>` /
        `skipped:reservation` / `skipped:budget_unavailable`) and selection
        moves to the next provider -- so a refused primary falls to a
        fallback that is unmetered or fits.

        Phase 19 D6 (key pools): each provider is tried on its key slot
        (`_KeyCursor`). A POOLED row answers a 429 or an auth error by
        cooling that slot and trying its next usable slot at once -- no
        backoff sleep, a fresh retry budget -- and moves to the next
        provider only when no slot is left (`skipped:key_cooldown` when none
        was usable from the start). Every slot attempt is its own row,
        reserved first when metered. A row without a pool runs exactly the
        old loop."""
        failure = _Failure()
        for provider in providers:
            cursor = _KeyCursor(provider, call.key_slot_pin)
            if cursor.slot is None:
                call.summary.append({"provider": provider.name, "skipped": "key_cooldown"})
                failure.cooling = True
                continue
            adapter = self._adapter(provider, cursor.slot, call.read_timeout)
            request = 0
            rotated = True
            while rotated:
                rotated = False
                for attempt in range(1, self.max_retries + 2):
                    request += 1
                    try:
                        reservation = self._reserve(call, provider)
                    except _AttemptSkipped as skipped:
                        failure.skip(call, skipped)
                        break
                    try:
                        result = adapter_call(adapter)
                    except AdapterError as exc:
                        failure.last_error = exc
                        if cursor.rotates_on(exc):
                            # A key-level answer: not the provider's failure
                            # unless the pool runs dry.
                            self._record_failed_attempt(
                                call, provider, request, exc, reservation, count_failure=False
                            )
                            if cursor.rotate(exc):
                                adapter = self._adapter(provider, cursor.slot, call.read_timeout)
                                rotated = True
                            elif exc.retryable:
                                routing.note_failure(provider)
                            break
                        slow = exc.error_type == "timeout" and not call.retry_timeouts
                        self._record_failed_attempt(
                            call, provider, request, exc, reservation, count_failure=not slow
                        )
                        if slow or not exc.retryable:
                            break
                        time.sleep(self.backoff_seconds * attempt)
                        continue
                    except Exception:
                        exc = AdapterError("unknown", retryable=False)
                        self._record_failed_attempt(call, provider, request, exc, reservation)
                        failure.last_error = exc
                        break
                    except BaseException:
                        self._abandon(call, provider, reservation)
                        raise
                    call.summary.append(self._attempt_entry(provider, request, None))
                    routing.note_success(provider)
                    return provider, result, reservation
        self._raise_failure(call, failure)

    def _record_failed_attempt(
        self, call, provider, attempt, exc, reservation=None, *, count_failure=True
    ):
        """One failed adapter request: its summary entry and its own,
        non-final `ModelUsage` row (cost 0 -- nothing was served -- unless
        the error carries an answer that was billed, `exc.billed`). A metered
        attempt's reserved row is closed (its reservation released).
        A retryable failure also counts towards the provider's cooldown
        (Phase 19 D6, `ai_core.routing.note_failure`) -- except, with
        `count_failure=False`, a pooled row's 429 that rotated to another key
        and a timeout of a `retry_timeouts=False` call (Phase 22 D5)."""
        call.summary.append(self._attempt_entry(provider, attempt, exc))
        if exc.retryable and count_failure:
            routing.note_failure(provider)
        self._record(
            call,
            provider=provider,
            result=exc.billed,
            success=False,
            error_type=exc.error_type,
            is_final=False,
            extra_report={"error_reason": exc.reason} if exc.reason else None,
            reservation=reservation,
        )

    def _finalize_failure(self, call):
        """Total failure: the call's LAST attempt row becomes its final row
        (D2) -- it gains the attempts summary and the compression block,
        and `on_usage` sees it, exactly once. Saved on the connection that
        wrote it (the reservation alias for a metered attempt, D4)."""
        usage = call.last_row
        report = dict(usage.context_report or {})
        report["attempts"] = list(call.summary)
        if call.compression is not None:
            report["compression"] = call.compression
        usage.context_report = report
        usage.is_final = True
        usage.save(
            using=call.last_row_db, update_fields=["context_report", "is_final", "updated_at"]
        )
        usage._state.db = "default"
        if call.on_usage is not None:
            call.on_usage(usage)
        return usage

    # --- non-streaming path ---

    def _complete_sync(self, call, messages, providers, params, images=()):
        # Phase 7b D5: `images=` only when there are some, so every adapter
        # (and test double) without the keyword keeps working.
        extra = {"images": images} if images else {}
        provider, result, reservation = self._attempt_loop(
            call,
            providers,
            lambda adapter: adapter.complete(messages, params, purpose=call.purpose, **extra),
        )
        usage = self._record(
            call,
            provider=provider,
            result=result,
            success=True,
            error_type="",
            is_final=True,
            reservation=reservation,
        )
        return GatewayResult(text=result.text, usage=usage, finish_reason=result.finish_reason)

    # --- streaming path ---

    def _stream_generator(self, call, messages, providers, params):
        # Acquire the first chunk with retry/fallback (and, Phase 19 D6, key
        # pool rotation), one row per failed attempt -- the same
        # `_attempt_loop` as the synchronous path; once streaming has begun,
        # errors are terminal (no mid-stream retry) and land on the served
        # attempt's final row. Phase 19 D4: each metered attempt is reserved
        # first; the served attempt's reserved row is closed in the
        # `finally` below -- success, error and client disconnect alike.
        def first_chunk_of(adapter):
            candidate = adapter.stream(messages, params, purpose=call.purpose)
            try:
                chunk = next(candidate)
            except StopIteration as stop:  # empty but successful stream
                return None, None, stop.value
            return candidate, chunk, None

        provider_used, acquired, reservation = self._attempt_loop(call, providers, first_chunk_of)
        gen, first_chunk, empty_result = acquired

        if gen is None:  # empty stream — still a success, still accounted
            self._record(
                call,
                provider=provider_used,
                result=empty_result,
                success=True,
                error_type="",
                is_final=True,
                reservation=reservation,
            )
            return

        streamed_chars = len(first_chunk or "")
        error_type = None
        error_reason = ""
        result = None
        try:
            yield first_chunk
            while True:
                try:
                    chunk = next(gen)
                except StopIteration as stop:
                    result = stop.value
                    break
                except AdapterError as exc:
                    error_type = exc.error_type
                    result = exc.billed  # reported cost, when it was answered
                    # Phase 19 D6 (branch 3 review): a 429 or an auth error
                    # after the first chunk is still terminal for this
                    # stream, but it says the same about the KEY as one
                    # before it -- cool that pooled slot, so the next call
                    # starts on another key instead of the one just refused.
                    self._cool_slot_mid_stream(provider_used, exc)
                    # Once streaming has begun there is no mid-stream retry
                    # (the docstring's own rule), but the adapter's
                    # classification still matters to a caller deciding
                    # whether to retry the WHOLE call later (e.g. a
                    # background extraction job).
                    error_reason = exc.reason
                    raise GatewayError(
                        exc.error_type, retryable=exc.retryable, reason=exc.reason
                    ) from exc
                streamed_chars += len(chunk)
                yield chunk
        except GeneratorExit:
            error_type = "client_disconnect"
            raise
        finally:
            self._record(
                call,
                provider=provider_used,
                result=result,
                success=error_type is None and result is not None,
                error_type=error_type or ("" if result is not None else "unknown"),
                is_final=True,
                # Interrupted stream: estimate what we managed to send.
                extra_report={
                    **({"usage_estimated": True} if result is None else {}),
                    **({"error_reason": error_reason} if error_reason else {}),
                },
                fallback_output_chars=streamed_chars,
                reservation=reservation,
            )

    @staticmethod
    def _cool_slot_mid_stream(provider, exc):
        """Cool the served attempt's key slot after a rotating error
        (`rate_limit` / `auth_error`) raised mid-stream. Pooled rows only
        (a row without a pool, or a pinned slot, never cools -- as in the
        attempt loop); best effort, the cooldown is advisory."""
        if not getattr(provider, "_key_pooled", False):
            return
        if exc.error_type not in pools.ROTATING_ERRORS:
            return
        pools.cool_slot(
            provider, getattr(provider, "_key_slot", 0), exc.error_type, exc.retry_after
        )

    # --- accounting ---

    @staticmethod
    def _new_call(**kwargs):
        return _Call(**kwargs)

    @staticmethod
    def _base_report(context_report, personal_data, budget_session=""):
        report = dict(context_report or {})
        if personal_data:
            # The row explains why only allowed providers were eligible.
            report["personal_data"] = True
        if budget_session:
            # A3 session window: budgets.spent() sums rows by this key.
            report[budgets.SESSION_KEY] = str(budget_session)[:64]
        return report

    def _no_provider_error(
        self, call, *, personal_data, local_only=False, vision=False, reference=False
    ):
        """The one no-provider exit of every entry point: records exactly one
        final `ModelUsage` row (`error_type="no_provider"`) and returns the
        `NoProviderAvailable` the caller raises. The row says why the
        eligible set was empty, and the exception's `routing_reason` (Phase
        7b D5) says the same. When several filters applied, the FIRST in
        this order wins: `all_cooling` -> `vision_required` /
        `image_reference_required` (the image filters: the most specific,
        a capability the call cannot do without) -> `local_only_required`
        (L3) -> `personal_data_required` (L1); "" when none applied."""
        reason = self._no_provider_reason(
            call,
            personal_data=personal_data,
            local_only=local_only,
            vision=vision,
            reference=reference,
        )
        self._record(
            call,
            provider=None,
            result=None,
            success=False,
            error_type="no_provider",
            is_final=True,
            routing_reason=reason,
        )
        return NoProviderAvailable(routing_reason=reason)

    @staticmethod
    def _no_provider_reason(call, *, personal_data, local_only, vision, reference):
        """The order above; shared with `provider_gap`."""
        if getattr(call, "all_cooling", False):
            return "all_cooling"
        if vision:
            return "vision_required"
        if reference:
            return "image_reference_required"
        if local_only:
            return "local_only_required"
        return "personal_data_required" if personal_data else ""

    def _adapter(self, provider, key_slot=0, read_timeout=None):
        kwargs = {
            "connect_timeout": self.connect_timeout,
            "read_timeout": self.read_timeout if read_timeout is None else read_timeout,
        }
        if key_slot:
            # Phase 19 D6: only a non-zero slot is passed, so a row without a
            # pool builds its adapter exactly as before.
            kwargs["key_slot"] = key_slot
        return get_adapter(provider, **kwargs)

    @staticmethod
    def _attempt_entry(provider, attempt, exc):
        entry = {
            "provider": provider.name,
            "attempt": attempt,
            "error_type": exc.error_type if exc else None,
        }
        if getattr(provider, "_key_pooled", False):
            # Phase 19 D6: a pooled row's entries name the slot (an index).
            entry["key_slot"] = getattr(provider, "_key_slot", 0)
        return entry

    @staticmethod
    def _row_report(call, provider):
        """The context report every row of the call starts from: the
        caller's context plus, for a provider attempt, its key slot (an
        index, never a value -- Phase 19 D6: the pool slot this attempt
        used) and its locality for this call."""
        context_report = dict(call.base_report or {})
        if provider is not None:
            context_report["key_slot"] = getattr(provider, "_key_slot", 0)
            context_report["locality"] = metering.locality_of(provider)
        return context_report

    def _record(
        self,
        call,
        *,
        provider,
        result,
        success,
        error_type,
        is_final,
        fallback_output_chars=0,
        routing_reason="",
        cost=None,
        extra_report=None,
        reservation=None,
    ):
        """The single in-process `ModelUsage` writer: one row per attempt
        (Phase 19 D2). `cost` overrides the token-priced cost (audio rows,
        A3); `extra_report` adds keys to this row's context_report.

        Every row of a call shares `call.call_id`, carries the caller's
        context (`call.base_report`: trace id, budget session, personal-data
        flag, ...) and, when a provider was attempted, its routing reason,
        its locality for this call and its key slot (an index -- never the
        env var's value). A FINAL row also carries the attempts summary and
        the compression block and is passed to `on_usage`. A row whose
        response carried a `generation_id` keeps it, and a row priced from
        configuration with one gets its own cost-correction task.

        Phase 19 D3/D4: a METERED attempt's row already exists -- the
        reservation committed it `in_flight` on the reservation alias -- so
        its outcome is written onto that row, on the alias, in autocommit
        (`reservations.close`), keeping `reserved_estimate_usd`; a cost above
        the reservation (a provider-reported one) also keeps
        `estimated_cost_before_correction`. A metered chat/embedding row
        carries `cost_source`: `provider` (the response reported its cost)
        or `configured_price`. Unmetered rows are created on `default`
        after the call, exactly as before."""
        latency_ms = int((time.monotonic() - call.started) * 1000)
        input_tokens = result.input_tokens if result else 0
        output_tokens = result.output_tokens if result else 0
        if result is None and fallback_output_chars:
            output_tokens = max(1, fallback_output_chars // 4)
        context_report = self._row_report(call, provider)
        if extra_report:
            context_report.update(extra_report)
        generation_id = (getattr(result, "generation_id", "") or "") if result is not None else ""
        if generation_id:
            context_report["generation_id"] = generation_id
        # Phase 23 D1: the host behind OpenRouter that answered (already
        # cleaned by the adapter); absent when the answer named none.
        upstream = getattr(result, "upstream", "") if result is not None else ""
        if isinstance(upstream, str) and upstream:
            context_report["upstream"] = upstream
        if is_final:
            context_report["attempts"] = list(call.summary)
            if call.compression is not None:
                context_report["compression"] = call.compression
        if result is not None and result.usage_estimated:
            context_report["usage_estimated"] = True
        if cost is None:
            cost, cost_source = self._token_cost(provider, result, input_tokens, output_tokens)
            if cost_source:
                context_report["cost_source"] = cost_source
        if reservation is not None:
            context_report["reserved_estimate_usd"] = str(reservation.estimate)
            if cost > reservation.estimate:
                context_report["estimated_cost_before_correction"] = str(reservation.estimate)

        values = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "latency_ms": latency_ms,
            "success": success,
            "error_type": error_type or "",
            "routing_reason": (
                getattr(provider, "_routing_reason", "") if provider else routing_reason
            ),
            "estimated_cost": cost,
            "context_report": context_report,
            "is_final": is_final,
        }
        if reservation is not None:
            usage = reservation.row
            for field, value in values.items():
                setattr(usage, field, value)
            written_on = reservation.db
            if reservation.unbudgeted_fallback:
                context_report["reservation_db"] = "default"
            try:
                reservations.close(usage, list(values), using=reservation.db)
            except DatabaseError:
                # The row stays `in_flight` at its estimate (conservative);
                # the stale-attempt beat closes it `lost`. Never fail a call
                # the provider already served over the accounting write.
                logger.warning("ai_core: could not close reservation for usage %s", usage.pk)
                usage._state.db = "default"
        else:
            user = call.actor if getattr(call.actor, "is_authenticated", False) else None
            usage = ModelUsage.objects.create(
                workspace=call.workspace,
                user=user,
                provider=provider,
                prompt_version=call.prompt_version,
                purpose=call.purpose,
                request_id=get_request_id() or "",
                backend=self.backend,
                call_id=call.call_id,
                attempt=call.next_attempt(),
                **values,
            )
            written_on = "default"
        call.last_row = usage
        call.last_row_db = written_on
        if context_report.get("cost_source") == "configured_price" and generation_id:
            self._schedule_cost_correction(usage.pk, using=written_on)
        if is_final and call.on_usage is not None:
            call.on_usage(usage)
        return usage

    @classmethod
    def _token_cost(cls, provider, result, input_tokens, output_tokens):
        """`(cost, cost_source)` of a chat/embedding row. Unmetered rows:
        the configured price (0 for local rows), no source -- as before.
        A metered row that returned a result: the provider-reported cost
        when present (`"provider"`), else the configured price
        (`"configured_price"`, corrected later when a generation id came
        back)."""
        configured = cls._estimate_cost(provider, input_tokens, output_tokens)
        if provider is None or result is None or not metering.is_metered(provider):
            return configured, ""
        reported = getattr(result, "reported_cost", None)
        if isinstance(reported, Decimal):
            return reported.quantize(_COST_PRECISION), "provider"
        return configured, "configured_price"

    @staticmethod
    def _estimate_cost(provider, input_tokens, output_tokens):
        if provider is None:
            return Decimal("0")
        cost = (
            Decimal(input_tokens) * provider.input_price_per_mtok
            + Decimal(output_tokens) * provider.output_price_per_mtok
        ) / _MTOK
        return cost.quantize(_COST_PRECISION)

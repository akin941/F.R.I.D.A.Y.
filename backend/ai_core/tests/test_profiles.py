"""Phase 23 (ADR-023): what the Claude 5 models behind OpenRouter need in a
request, and what OpenRouter's refusals become.

The real adapter runs over an `httpx.MockTransport`: no network, no key."""

import json
import logging
from decimal import Decimal

import httpx
import pytest

from accounts.services import register_user
from ai_core import brain, metering
from ai_core.adapters import get_adapter
from ai_core.adapters.base import AdapterError
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider, ModelUsage

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_PROFILES_KEY"
MESSAGES = [{"role": "user", "content": "selam"}]
THOUGHT = "GIZLI-DUSUNCE"
HAIKU, SONNET = brain.DAILY.model_id, brain.STRONG.model_id
NO_ROUTE_503 = "There is no available model provider that meets your routing requirements"


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


@pytest.fixture
def user():
    return register_user(email="profiles@test.dev", password="Str0ngDevPass!42", name="P")


def brain_row(spec=brain.DAILY, **fields):
    values = {"name": spec.name, **spec.fields(), "api_key_env_var": KEY_ENV, "is_active": True}
    return ModelProvider.objects.create(**{**values, **fields})


@pytest.fixture
def wire(monkeypatch):
    """`wire.answer` is what the server sends; `wire.sent` the request bodies."""

    class Wire:
        sent = []
        answer = None
        answers = None
        status = 200

        def __call__(self, request):
            self.sent.append(json.loads(request.content))
            if self.answers:
                self.answer = self.answers.pop(0)
            if isinstance(self.answer, list):
                frames = "".join(f"data: {json.dumps(item)}\n\n" for item in self.answer)
                return httpx.Response(
                    200,
                    content=(frames + "data: [DONE]\n\n").encode(),
                    headers={"content-type": "text/event-stream"},
                )
            return httpx.Response(self.status, json=self.answer)

    found = Wire()
    found.sent = []
    found.answer = chat("merhaba")
    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(found))
    return found


def usage(output=7, cost=0.002):
    return {
        "prompt_tokens": 3,
        "completion_tokens": output,
        "total_tokens": 3 + output,
        "cost": cost,
    }


def chat(content, finish_reason="stop", **message):
    return {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content, **message},
            }
        ],
        "usage": usage(),
    }


def chunk(finish_reason=None, usage=None, **delta):
    return {
        "id": "gen-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [{"index": 0, "finish_reason": finish_reason, "delta": delta}],
        **({"usage": usage} if usage else {}),
    }


def ask(user, purpose="chat", **kwargs):
    return InferenceGateway().complete(
        purpose, MESSAGES, actor=user, workspace=user.owned_workspaces.first(), **kwargs
    )


# --- the request


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("spec", "reasoning", "extra"),
    [(brain.DAILY, {"enabled": False}, 0), (brain.STRONG, {"effort": "low"}, 2048)],
)
@pytest.mark.parametrize("limit", [5, 64, 400, 24000])
def test_the_request_of_a_claude_5_row(user, wire, spec, reasoning, extra, limit, stream):
    brain_row(spec)
    params = {"max_tokens": limit, "temperature": 0}
    if stream:
        wire.answer = [chunk(content="mer"), chunk("stop", usage(), content="haba")]
        assert "".join(ask(user, params=params, stream=True)) == "merhaba"
    else:
        assert ask(user, params=params).text == "merhaba"
    (sent,) = wire.sent
    assert sent["max_tokens"] == limit + extra
    assert sent["reasoning"] == reasoning
    # The no-retention preferences survive next to it.
    assert sent["provider"] == {
        "zdr": True,
        "data_collection": "deny",
        "only": list(spec.upstreams),
    }
    for refused in ("temperature", "top_p", "top_k", "tool_choice", "tools"):
        assert refused not in sent
    assert params == {"max_tokens": limit, "temperature": 0}


def test_the_rows_own_cap_means_visible_text_too(user, wire):
    brain_row(brain.STRONG)
    ask(user)
    assert wire.sent[0]["max_tokens"] == brain.STRONG.max_output_tokens + 2048


def test_never_above_the_models_own_limit(wire):
    adapter = get_adapter(brain_row(brain.STRONG))
    assert adapter.effective_max_output_tokens({"max_tokens": 127_500}) == 128_000


def test_a_variant_of_the_model_has_the_same_profile(user, wire):
    brain_row(brain.DAILY, model_id=f"{HAIKU}:nitro")
    ask(user, params={"max_tokens": 64})
    assert wire.sent[0]["reasoning"] == {"enabled": False}


@pytest.mark.parametrize(
    "fields",
    [
        {"base_url": "https://cloud.example.test/v1", "upstream_providers": []},
        {"model_id": "some/other-model"},
    ],
)
def test_other_hosts_and_models_are_sent_what_the_caller_said(user, wire, fields):
    brain_row(brain.STRONG, **fields)
    ask(user, params={"max_tokens": 64, "temperature": 0})
    (sent,) = wire.sent
    assert (sent["max_tokens"], sent["temperature"]) == (64, 0)
    assert "reasoning" not in sent


@pytest.mark.parametrize("spec", [brain.DAILY, brain.STRONG])
@pytest.mark.parametrize("params", [{"max_tokens": 5}, {"max_tokens": 24000}, {}])
def test_the_reservation_covers_what_the_request_permits(user, wire, spec, params):
    row = brain_row(spec)
    result = ask(user, params=params)
    permitted = Decimal(wire.sent[0]["max_tokens"]) * row.ceiling_output_price_per_mtok / 10**6
    reserved = Decimal(result.usage.context_report["reserved_estimate_usd"])
    assert reserved >= permitted
    assert reserved == metering.token_estimate(
        row, capability="chat", input_tokens=metering.message_tokens(MESSAGES), params=params
    )


# --- thinking never gets out


def test_thinking_is_not_the_answer(user, wire, caplog):
    brain_row(brain.STRONG)
    wire.answer = chat("merhaba", reasoning=THOUGHT, reasoning_details=[{"text": THOUGHT}])
    with caplog.at_level(logging.DEBUG, logger="ai_core"):
        result = ask(user)
    assert result.text == "merhaba"
    assert THOUGHT not in json.dumps(ModelUsage.objects.get().context_report)
    assert THOUGHT not in caplog.text


def test_chunks_with_nothing_but_thinking(user, wire):
    brain_row(brain.STRONG)
    wire.answer = [
        chunk(role="assistant", reasoning=THOUGHT),
        chunk(content=None, reasoning=THOUGHT),
        chunk(content="", reasoning_details=[{"text": THOUGHT}]),
        chunk(content="mer"),
        chunk("stop", usage(), content="haba"),
    ]
    assert list(ask(user, stream=True)) == ["mer", "haba"]


# --- a limit spent before the first word


@pytest.mark.parametrize("stream", [False, True])
def test_an_empty_answer_at_the_limit_is_an_error_that_was_paid_for(user, wire, stream):
    brain_row(brain.STRONG)
    wire.answer = (
        [chunk(reasoning=THOUGHT), chunk("length", usage(2112), content="")]
        if stream
        else chat("", "length", reasoning=THOUGHT) | {"usage": usage(2112)}
    )
    with pytest.raises(GatewayError) as raised:
        list(ask(user, stream=True)) if stream else ask(user)
    assert (raised.value.error_type, raised.value.retryable) == ("empty_answer", False)
    row = ModelUsage.objects.get()
    assert (row.success, row.error_type, row.is_final) == (False, "empty_answer", True)
    assert (row.output_tokens, row.estimated_cost) == (2112, Decimal("0.002"))


def test_only_spaces_before_the_limit_keep_the_reported_cost(user, wire):
    brain_row(brain.STRONG)
    wire.answer = [chunk(content=" \n"), chunk("length", usage(2112), content="")]
    with pytest.raises(GatewayError) as raised:
        list(ask(user, stream=True))
    assert raised.value.error_type == "empty_answer"
    row = ModelUsage.objects.get()
    assert (row.success, row.output_tokens, row.estimated_cost) == (False, 2112, Decimal("0.002"))
    assert "usage_estimated" not in row.context_report


def test_another_row_answers_after_an_empty_one(user, wire):
    brain_row(brain.STRONG, name="first", priority=1)
    brain_row(brain.DAILY, name="second")
    wire.answers = [chat("", "length"), chat("merhaba")]
    assert ask(user).text == "merhaba"
    assert ModelUsage.objects.count() == 2


def test_a_cut_answer_is_still_an_answer(user, wire):
    brain_row(brain.DAILY)
    wire.answer = chat("mer", "length")
    assert ask(user, params={"max_tokens": 5}).finish_reason == "length"


# --- OpenRouter's refusals

SECRET = "sk-or-RAW-BODY"
LIMIT_SOURCE = {"limit_source": "openrouter_key_limit"}
REFUSALS = [
    # status, message, metadata, error type, reason, retryable
    (401, "x", {}, "auth_error", "", False),
    (402, "x", {}, "provider_error", "no_credit", False),
    (403, "x", LIMIT_SOURCE, "provider_error", "key_limit", False),
    (403, "x", {}, "provider_error", "", False),
    (404, "No endpoints found", {}, "provider_error", "no_route", False),
    (429, "x", {}, "rate_limit", "", True),
    (500, "x", {}, "provider_error", "", True),
    (502, "x", {}, "provider_error", "upstream_trouble", True),
    (503, NO_ROUTE_503, {}, "provider_error", "no_route", True),
    (503, "x", {}, "provider_error", "upstream_trouble", True),
    (529, "x", {}, "provider_error", "upstream_trouble", True),
]


def _call(kind, row):
    adapter = get_adapter(row)
    if kind == "embed":
        return adapter.embed(["bir"])
    if kind == "stream":
        return list(adapter.stream(MESSAGES, {"max_tokens": 5}))
    return adapter.complete(MESSAGES, {"max_tokens": 5})


@pytest.mark.parametrize("in_answer", [False, True], ids=["status", "answer-200"])
@pytest.mark.parametrize("kind", ["complete", "stream", "embed"])
@pytest.mark.parametrize(
    ("status", "message", "metadata", "error_type", "reason", "retryable"), REFUSALS
)
def test_a_refusal_has_a_type_and_a_reason(
    wire, kind, in_answer, status, message, metadata, error_type, reason, retryable
):
    row = brain_row(brain.MEMORY if kind == "embed" else brain.DAILY)
    error = {"code": status, "message": f"{message} {SECRET}", "metadata": metadata}
    wire.answer = {"error": error}
    if in_answer:
        if kind == "stream":
            wire.answer = [{**chunk("error", content=""), "error": error}]
    else:
        wire.status = status
    with pytest.raises(AdapterError) as raised:
        _call(kind, row)
    found = raised.value
    assert (found.error_type, found.reason, found.retryable) == (error_type, reason, retryable)
    assert SECRET not in str(found)


def test_the_reason_reaches_the_caller_and_the_usage_row(user, wire):
    brain_row(brain.DAILY)
    wire.status, wire.answer = 402, {"error": {"code": 402, "message": SECRET}}
    with pytest.raises(GatewayError) as raised:
        ask(user)
    assert raised.value.reason == "no_credit"
    report = ModelUsage.objects.get().context_report
    assert report["error_reason"] == "no_credit"
    assert SECRET not in json.dumps(report)


def test_an_error_in_the_middle_of_a_stream(user, wire):
    brain_row(brain.DAILY)
    error = {"code": 502, "message": SECRET}
    wire.answer = [chunk(content="mer"), {**chunk("error", content=""), "error": error}]
    pieces = ask(user, stream=True)
    assert next(pieces) == "mer"
    with pytest.raises(GatewayError) as raised:
        next(pieces)
    assert (raised.value.error_type, raised.value.reason) == ("provider_error", "upstream_trouble")
    assert ModelUsage.objects.get().context_report["error_reason"] == "upstream_trouble"


@pytest.mark.parametrize("stream", [False, True])
def test_a_finish_reason_error_without_an_error_object(wire, stream):
    row = brain_row(brain.DAILY)
    wire.answer = [chunk("error", content="")] if stream else chat("", "error")
    with pytest.raises(AdapterError) as raised:
        _call("stream" if stream else "complete", row)
    assert raised.value.error_type == "provider_error"


@pytest.mark.parametrize("answer", [{"id": "x"}, {"id": "x", "choices": []}])
def test_an_answer_without_choices(wire, answer):
    wire.answer = answer
    with pytest.raises(AdapterError, match="no choices"):
        _call("complete", brain_row(brain.DAILY))


# --- embeddings


def _vectors():
    return {
        "object": "list",
        "model": "m",
        "data": [{"object": "embedding", "index": 0, "embedding": [0.5, 0.25]}],
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }


def test_openrouter_is_asked_for_plain_numbers(wire):
    wire.answer = _vectors()
    assert _call("embed", brain_row(brain.MEMORY)).vectors == [[0.5, 0.25]]
    assert wire.sent[0]["encoding_format"] == "float"
    assert wire.sent[0]["provider"]["zdr"] is True


def test_another_host_is_asked_as_before(wire):
    wire.answer = _vectors()
    fields = {"base_url": "http://127.0.0.1:11434/v1", "upstream_providers": []}
    _call("embed", brain_row(brain.MEMORY, **fields))
    assert wire.sent[0] == {
        "model": brain.MEMORY.model_id,
        "input": ["bir"],
        "encoding_format": "base64",  # the SDK's own default
    }

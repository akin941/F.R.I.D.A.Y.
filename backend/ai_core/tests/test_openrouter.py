"""Phase 23 D7: the two OpenRouter lookups. An `httpx.MockTransport` stands in
for the network; no real key."""

import traceback
from decimal import Decimal

import httpx
import pytest

from ai_core import openrouter
from ai_core.openrouter import KeyInfo, OpenRouterClient, OpenRouterError, ZdrEndpoint

KEY = "sk-or-v1-placeholder-not-a-key"


@pytest.fixture
def wire(monkeypatch):
    """`wire.answer` is the response, or an exception to raise."""

    class Wire(list):
        answer = httpx.Response(200, json={"data": []})

    sent = Wire()

    def handler(request):
        sent.append(request)
        if isinstance(sent.answer, Exception):
            raise sent.answer
        return sent.answer

    monkeypatch.setattr(OpenRouterClient, "transport", httpx.MockTransport(handler))
    return sent


def entry(**fields):
    return {
        "model_id": "a/model",
        "tag": "amazon-bedrock",
        "provider_name": "Amazon Bedrock",
        "safety_retention": False,
        "status": 0,
        **fields,
    }


def test_the_public_list_is_read_without_the_key(wire, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    wire.answer = httpx.Response(
        200,
        json={
            "data": [
                entry(),
                entry(tag="google-vertex/global", safety_retention=True),
                entry(tag="x", safety_retention="no"),
                entry(tag=None),
                "junk",
            ]
        },
    )
    assert OpenRouterClient().zdr_endpoints() == [
        ZdrEndpoint("a/model", "amazon-bedrock", False),
        ZdrEndpoint("a/model", "google-vertex/global", True),
        ZdrEndpoint("a/model", "x", None),
    ]
    assert str(wire[0].url) == "https://openrouter.ai/api/v1/endpoints/zdr"
    assert "authorization" not in wire[0].headers


def test_a_tag_without_its_region_is_the_upstream():
    assert ZdrEndpoint("m", "google-vertex/global", False).upstream == "google-vertex"
    assert ZdrEndpoint("m", "amazon-bedrock", False).upstream == "amazon-bedrock"


@pytest.mark.parametrize("wrapped", [True, False])
def test_the_key_info_is_read_from_either_envelope(wire, wrapped):
    fields = {"limit": 10, "limit_reset": "monthly", "limit_remaining": 8.76, "usage_monthly": 1.24}
    wire.answer = httpx.Response(200, json={"data": fields} if wrapped else fields)
    assert OpenRouterClient().key_info(KEY) == KeyInfo(
        limit=Decimal("10"),
        limit_reset="monthly",
        limit_remaining=Decimal("8.76"),
        usage_monthly=Decimal("1.24"),
    )
    assert wire[0].headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(wire[0].url)


@pytest.mark.parametrize("body", [{}, [], {"data": {"limit": None}}, {"limit": True}])
def test_an_unknown_key_answer_is_empty_information(wire, body):
    wire.answer = httpx.Response(200, json=body)
    assert OpenRouterClient().key_info(KEY) == KeyInfo()


FAILURES = [
    (httpx.Response(401), "refused"),
    (httpx.Response(403), "refused"),
    (httpx.Response(500, text="boom"), "bad_status"),
    (httpx.Response(302, headers={"location": "https://example.test/"}), "bad_status"),
    (httpx.Response(200, text="<html>"), "unreadable"),
    (httpx.ConnectError("no route"), "unreachable"),
    (httpx.ReadTimeout("slow"), "unreachable"),
]


@pytest.mark.parametrize(("answer", "code"), FAILURES)
def test_every_failure_is_one_code_and_never_holds_the_key(wire, answer, code):
    wire.answer = answer
    with pytest.raises(OpenRouterError) as caught:
        OpenRouterClient().key_info(KEY)
    assert caught.value.code == code
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert KEY not in "".join(traceback.format_exception(caught.value))
    assert len(wire) == 1  # a redirect is not followed


def test_an_answer_over_the_size_cap_is_refused(wire, monkeypatch):
    monkeypatch.setattr(openrouter, "ZDR_MAX_BYTES", 50)
    wire.answer = httpx.Response(200, json={"data": [entry()]})
    with pytest.raises(OpenRouterError) as caught:
        OpenRouterClient().zdr_endpoints()
    assert caught.value.code == "too_large"


def test_an_answer_that_never_ends_is_given_up(wire, monkeypatch):
    monkeypatch.setattr(openrouter, "DEADLINE_SECONDS", -1)
    wire.answer = httpx.Response(200, json={"data": [entry()]})
    with pytest.raises(OpenRouterError) as caught:
        OpenRouterClient().zdr_endpoints()
    assert caught.value.code == "unreachable"


@pytest.mark.parametrize("body", [{"data": []}, {"data": [{}]}, {"other": 1}, []])
def test_a_list_without_a_usable_entry_is_an_error_not_an_empty_list(wire, body):
    wire.answer = httpx.Response(200, json=body)
    with pytest.raises(OpenRouterError) as caught:
        OpenRouterClient().zdr_endpoints()
    assert caught.value.code == "unreadable"


@pytest.mark.parametrize("key", ["", "with\nnewline", "ş", "with space", None])
def test_a_key_that_cannot_be_a_header_is_not_sent(wire, key):
    with pytest.raises(OpenRouterError) as caught:
        OpenRouterClient().key_info(key)
    assert caught.value.code == "refused"
    assert wire == []

"""Phase 23 D1/D2 (ADR-023): OpenRouter requests always carry the
no-retention `provider` object, an answer's upstream name is recorded, and
personal data needs both the owner's flag and a named upstream list.

The real adapter runs over an `httpx.MockTransport`: no network, no key."""

import json
from decimal import Decimal

import httpx
import pytest
from django.contrib.admin import site as admin_site
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.services import register_user
from ai_core import upstreams
from ai_core.adapters import get_adapter
from ai_core.adapters.base import AdapterError
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider, ModelUsage
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_UPSTREAMS_KEY"
OPENROUTER = "https://openrouter.ai/api/v1"
ELSEWHERE = "https://cloud.example.test/v1"
MESSAGES = [{"role": "user", "content": "hi"}]
UPSTREAMS = ["amazon-bedrock", "google-vertex"]
NO_RETENTION = {"zdr": True, "data_collection": "deny"}
NOT_OPENROUTER = [
    "https://openrouter.ai.example.com/api/v1",
    "https://notopenrouter.ai/api/v1",
    "https://openrouter.ai@example.com/api/v1",
    "https://example.com/openrouter.ai/v1",
    "https://openrouter.example/v1",
    "http://127.0.0.1:11434/v1",
]


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    settings.VOICE_TTS_ROUTES = {}
    settings.VOICE_TTS_PROVIDER_PARAMS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")
    for name in ("OPENAI_BASE_URL", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def user():
    return register_user(email="upstream@test.dev", password="Str0ngDevPass!42", name="U")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


def row(name="router", **fields):
    defaults = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "capability": ModelProvider.Capability.CHAT,
        "model_id": "m",
        "base_url": OPENROUTER,
        "api_key_env_var": KEY_ENV,
        "priority": 1,
        "input_price_per_mtok": Decimal("1"),
        "output_price_per_mtok": Decimal("2"),
        "max_output_tokens": 100,
    }
    return ModelProvider.objects.create(name=name, **{**defaults, **fields})


@pytest.fixture
def wire(monkeypatch):
    """Every request the real adapters send; `wire.answer` overrides the
    canned response with `(status, body)`."""

    class Wire(list):
        answer = None
        extra = {}

    sent = Wire()

    def handler(request):
        sent.append(request)
        if sent.answer is not None:
            status, body = sent.answer
            return httpx.Response(status, json=body)
        body = json.loads(request.content)
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "model": "m",
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.5]}],
                    "usage": {"prompt_tokens": 7, "total_tokens": 7},
                    **sent.extra,
                },
            )
        usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
        if body.get("stream"):
            base = {"id": "gen-1", "object": "chat.completion.chunk", "created": 1, "model": "m"}
            choice = {"index": 0, "delta": {"content": "ok"}, "finish_reason": None}
            chunks = [
                {**base, "choices": [choice], **sent.extra},
                {**base, "choices": [], "usage": usage},
            ]
            text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=text + "data: [DONE]\n\n",
            )
        message = {"role": "assistant", "content": "ok"}
        return httpx.Response(
            200,
            json={
                "id": "gen-1",
                "object": "chat.completion",
                "created": 1,
                "model": "m",
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": usage,
                **sent.extra,
            },
        )

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))
    return sent


def drain(generator):
    while True:
        try:
            next(generator)
        except StopIteration as stop:
            return stop.value


def send(provider, kind):
    adapter = get_adapter(provider)
    if kind == "sync":
        return adapter.complete(MESSAGES, {})
    if kind == "stream":
        return drain(adapter.stream(MESSAGES, {}))
    return adapter.embed(["hi"])


KINDS = ("sync", "stream", "embed")


# --- D1: the request ---------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_every_openrouter_request_demands_no_retention(wire, kind):
    send(row(), kind)
    assert json.loads(wire[0].content)["provider"] == NO_RETENTION


@pytest.mark.parametrize("kind", KINDS)
def test_named_upstreams_are_sent_as_only(wire, kind):
    send(row(upstream_providers=UPSTREAMS), kind)
    assert json.loads(wire[0].content)["provider"] == {**NO_RETENTION, "only": UPSTREAMS}


@pytest.mark.parametrize(
    ("kind", "body"),
    [
        ("sync", b'{"messages":[{"role":"user","content":"hi"}],"model":"m","max_tokens":100}'),
        (
            "stream",
            b'{"messages":[{"role":"user","content":"hi"}],"model":"m","max_tokens":100,'
            b'"stream":true,"stream_options":{"include_usage":true}}',
        ),
        ("embed", b'{"input":["hi"],"model":"m","encoding_format":"base64"}'),
    ],
)
def test_other_hosts_get_the_same_bytes_as_before(wire, kind, body):
    # The upstream list means nothing on another host and is not sent.
    send(row(base_url=ELSEWHERE, upstream_providers=UPSTREAMS), kind)
    assert wire[0].content == body


@pytest.mark.parametrize(
    "url",
    [
        OPENROUTER,
        "https://eu.openrouter.ai/api/v1",
        "https://OpenRouter.AI/api/v1",
        "https://openrouter.ai./api/v1",
        "https://openrouter.ai:443/api/v1",
        "https://user@openrouter.ai/api/v1",
        # The HTTP client maps the ideographic full stop to a dot.
        "https://eu\u3002openrouter.ai/api/v1",
    ],
)
def test_openrouter_hosts(url):
    assert upstreams.is_openrouter(ModelProvider(base_url=url))


@pytest.mark.parametrize("url", NOT_OPENROUTER)
def test_look_alike_hosts_are_not_openrouter(wire, url):
    provider = row(base_url=url)
    assert not upstreams.is_openrouter(provider)
    send(provider, "sync")
    assert "provider" not in json.loads(wire[0].content)


@pytest.mark.parametrize("url", ["", "https://", "not a url", "https://[bad/v1", None])
def test_unusable_urls_are_not_openrouter(url):
    assert not upstreams.is_openrouter(ModelProvider(base_url=url))


def test_an_empty_base_url_follows_the_sdks_own_env_fallback(wire, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", OPENROUTER)
    send(row(base_url=""), "sync")
    assert wire[0].url.host == "openrouter.ai"
    assert json.loads(wire[0].content)["provider"] == NO_RETENTION


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("stored", ["amazon-bedrock", {"a": 1}, ["Bad Slug"], [None]])
def test_a_malformed_stored_list_sends_nothing(wire, kind, stored):
    with pytest.raises(AdapterError) as caught:
        send(row(upstream_providers=stored), kind)
    assert (caught.value.error_type, caught.value.retryable) == ("invalid_request", False)
    assert wire == []


def test_the_anthropic_adapter_refuses_an_openrouter_host():
    provider = row(provider_type=ModelProvider.ProviderType.ANTHROPIC)
    for kind in ("sync", "stream"):
        with pytest.raises(AdapterError) as caught:
            send(provider, kind)
        assert (caught.value.error_type, caught.value.retryable) == ("invalid_request", False)


@pytest.mark.parametrize("status", [402, 404])
@pytest.mark.parametrize("kind", KINDS)
def test_no_credit_and_no_endpoint_are_safe_and_final(wire, kind, status):
    wire.answer = (status, {"error": {"code": status, "message": "secret detail"}})
    with pytest.raises(AdapterError) as caught:
        send(row(), kind)
    assert (caught.value.error_type, caught.value.retryable) == ("provider_error", False)
    assert "secret detail" not in str(caught.value)
    assert len(wire) == 1


def test_no_endpoint_ends_the_gateway_call_after_one_request(wire, user, workspace):
    row()
    wire.answer = (404, {"error": {"message": "No endpoints found"}})
    with pytest.raises(GatewayError) as caught:
        InferenceGateway().complete("chat", MESSAGES, actor=user, workspace=workspace)
    assert (caught.value.error_type, caught.value.retryable) == ("provider_error", False)
    assert len(wire) == 1


# --- D1: the answer ----------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
def test_the_upstream_is_recorded(wire, user, workspace, stream):
    row()
    wire.extra = {"provider": "Amazon Bedrock"}
    result = InferenceGateway().complete(
        "chat", MESSAGES, actor=user, workspace=workspace, stream=stream
    )
    if stream:
        assert "".join(result) == "ok"
    assert ModelUsage.objects.get().context_report["upstream"] == "Amazon Bedrock"


def test_the_upstream_of_an_embedding_is_recorded(wire, user, workspace):
    row(capability="embedding")
    wire.extra = {"provider": "Amazon Bedrock"}
    InferenceGateway().embed("memory.retrieval", ["hi"], actor=user, workspace=workspace)
    assert ModelUsage.objects.get().context_report["upstream"] == "Amazon Bedrock"


@pytest.mark.parametrize(
    ("base_url", "extra"),
    [(OPENROUTER, {}), (OPENROUTER, {"provider": 7}), (ELSEWHERE, {"provider": "Someone"})],
)
def test_no_upstream_entry_without_a_name_from_openrouter(wire, user, workspace, base_url, extra):
    row(base_url=base_url)
    wire.extra = extra
    InferenceGateway().complete("chat", MESSAGES, actor=user, workspace=workspace)
    assert "upstream" not in ModelUsage.objects.get().context_report


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Google", "Google"),
        ("google-vertex/global", "google-vertex/global"),
        ("  Amazon \x1b[31m\n Bedrock\x00 ", "Amazon 31m Bedrock"),
        ("x" * 500, "x" * 40),
        ({"name": "Google", "id": 1}, "Google"),
        ({"slug": "amazon-bedrock"}, "amazon-bedrock"),
        ({"other": "x"}, ""),
        (["Google"], ""),
        (None, ""),
        (True, ""),
    ],
)
def test_upstream_names_are_cleaned(value, expected):
    assert upstreams.clean_upstream_name(value) == expected


@pytest.mark.parametrize(
    ("cost", "expected", "source"),
    [
        (0.0000123, Decimal("0.000012"), "provider"),
        (None, Decimal("0.000007"), "configured_price"),
        ("junk", Decimal("0.000007"), "configured_price"),
    ],
)
def test_embedding_cost_is_the_reported_one_when_present(
    wire, user, workspace, cost, expected, source
):
    row(capability="embedding")
    usage = {"prompt_tokens": 7, "total_tokens": 7}
    wire.extra = {"usage": usage if cost is None else {**usage, "cost": cost}}
    InferenceGateway().embed("memory.retrieval", ["hi"], actor=user, workspace=workspace)
    saved = ModelUsage.objects.get()
    assert saved.estimated_cost == expected
    assert saved.context_report["cost_source"] == source


# --- D2: may this row receive personal data? ---------------------------------


@pytest.mark.parametrize(
    ("fields", "allowed"),
    [
        ({"personal_data_allowed": True, "upstream_providers": UPSTREAMS}, True),
        (
            {
                "personal_data_allowed": True,
                "upstream_providers": UPSTREAMS,
                "capability": "embedding",
            },
            True,
        ),
        ({"personal_data_allowed": False, "upstream_providers": UPSTREAMS}, False),
        ({"personal_data_allowed": True, "upstream_providers": []}, False),
        ({"personal_data_allowed": True, "upstream_providers": "amazon-bedrock"}, False),
        *(
            (
                {
                    "personal_data_allowed": True,
                    "upstream_providers": UPSTREAMS,
                    "capability": capability,
                },
                False,
            )
            for capability in ("stt", "tts", "image")
        ),
        (
            {
                "personal_data_allowed": True,
                "upstream_providers": UPSTREAMS,
                "provider_type": "anthropic",
            },
            False,
        ),
        # Another host stays the owner's own decision.
        ({"personal_data_allowed": True, "base_url": ELSEWHERE}, True),
        ({"personal_data_allowed": True, "base_url": ELSEWHERE, "capability": "tts"}, True),
    ],
)
def test_the_one_personal_data_rule(fields, allowed):
    provider = row(**fields)
    assert upstreams.may_receive_personal_data(provider) is allowed
    assert bool(upstreams.personal_data_gap(provider)) is not allowed


@pytest.mark.parametrize("stream", [False, True])
def test_personal_chat_without_named_upstreams_fails_closed(wire, user, workspace, stream):
    provider = row(personal_data_allowed=True)
    arguments = {"actor": user, "workspace": workspace, "personal_data": True, "stream": stream}
    with pytest.raises(NoProviderAvailable) as caught:
        InferenceGateway().complete("chat", MESSAGES, **arguments)
    assert caught.value.routing_reason == "personal_data_required"
    assert wire == []
    # Read on every call: naming the upstreams is enough, nothing is cached.
    ModelProvider.objects.filter(pk=provider.pk).update(upstream_providers=UPSTREAMS)
    result = InferenceGateway().complete("chat", MESSAGES, **arguments)
    if stream:
        list(result)
    assert json.loads(wire[0].content)["provider"]["only"] == UPSTREAMS


def test_personal_embedding_without_named_upstreams_fails_closed(wire, user, workspace):
    row(capability="embedding", personal_data_allowed=True)
    with pytest.raises(NoProviderAvailable):
        InferenceGateway().embed(
            "memory.retrieval", ["hi"], actor=user, workspace=workspace, personal_data=True
        )
    assert wire == []


def test_a_flag_set_by_hand_never_opens_openrouter_audio_or_images(wire, user, workspace):
    for capability in ("stt", "tts", "image"):
        row(
            capability,
            capability=capability,
            personal_data_allowed=True,
            upstream_providers=UPSTREAMS,
            price_per_image=Decimal("0.01"),
        )
    gateway = InferenceGateway()
    who = {"actor": user, "workspace": workspace}
    with pytest.raises(NoProviderAvailable):
        gateway.transcribe("voice.stt", b"", **who)
    with pytest.raises(NoProviderAvailable):
        gateway.synthesize("voice.tts", "merhaba", **who)
    with pytest.raises(NoProviderAvailable):
        gateway.generate_image("image.generate", "a square", personal_data=True, **who)
    # A pin cannot widen the rule either.
    with pytest.raises(NoProviderAvailable):
        gateway.synthesize("voice.tts", "merhaba", only_provider="tts", **who)
    assert wire == []


# --- set_provider_personal_data (D2) -----------------------------------------


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({}, "upstream_providers is empty"),
        ({"capability": "tts", "upstream_providers": UPSTREAMS}, "cannot carry"),
        ({"capability": "image"}, "cannot carry"),
    ],
)
def test_allow_is_refused_with_its_reason_and_audited(fields, reason):
    provider = row(is_active=False, **fields)
    with pytest.raises(CommandError, match=reason):
        call_command("set_provider_personal_data", "router", "--allow", "--activate")
    provider.refresh_from_db()
    assert (provider.personal_data_allowed, provider.is_active) == (False, False)
    entry = AuditLog.objects.get(action="ai_core.provider_personal_data_set")
    assert reason in entry.metadata["refused"]
    assert entry.metadata["changed"] is False


def test_allow_works_once_upstreams_are_named_and_deny_always_works():
    provider = row(upstream_providers=UPSTREAMS)
    call_command("set_provider_personal_data", "router", "--allow")
    provider.refresh_from_db()
    assert provider.personal_data_allowed is True
    ModelProvider.objects.update(upstream_providers=[])
    call_command("set_provider_personal_data", "router", "--deny", "--deactivate")
    provider.refresh_from_db()
    assert (provider.personal_data_allowed, provider.is_active) == (False, False)


# --- set_provider_upstreams (D1) ---------------------------------------------


def test_upstreams_command_sets_clears_and_audits(capsys):
    provider = row(personal_data_allowed=True)
    call_command("set_provider_upstreams", "router", *UPSTREAMS)
    provider.refresh_from_db()
    assert provider.upstream_providers == UPSTREAMS
    call_command("set_provider_upstreams", "router", *UPSTREAMS)
    assert "(unchanged)" in capsys.readouterr().out
    call_command("set_provider_upstreams", "router", "--clear")
    provider.refresh_from_db()
    assert provider.upstream_providers == []
    assert "personal data is now refused" in capsys.readouterr().out
    entries = AuditLog.objects.filter(action="ai_core.provider_upstreams_set").order_by(
        "created_at"
    )
    assert [
        (e.metadata["previous"], e.metadata["requested"], e.metadata["changed"]) for e in entries
    ] == [
        ([], UPSTREAMS, True),
        (UPSTREAMS, UPSTREAMS, False),
        (UPSTREAMS, [], True),
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["Amazon-Bedrock"],
        ["amazon bedrock"],
        ["a/b/c"],
        ["../x"],
        ["x" * 65],
        ["a", "a"],
        [f"u{i}" for i in range(11)],
        ["amazon-bedrock", "--clear"],
    ],
)
def test_upstreams_command_refuses_bad_input(arguments):
    provider = row()
    with pytest.raises(CommandError):
        call_command("set_provider_upstreams", "router", *arguments)
    provider.refresh_from_db()
    assert provider.upstream_providers == []


@pytest.mark.parametrize("fields", [{"base_url": ELSEWHERE}, {"capability": "tts"}])
def test_upstreams_command_refuses_a_row_they_mean_nothing_on(fields):
    provider = row(**fields)
    with pytest.raises(CommandError, match="refused"):
        call_command("set_provider_upstreams", "router", "amazon-bedrock")
    provider.refresh_from_db()
    assert provider.upstream_providers == []
    assert AuditLog.objects.get(action="ai_core.provider_upstreams_set").metadata["refused"]


def test_upstreams_command_unknown_row():
    with pytest.raises(CommandError):
        call_command("set_provider_upstreams", "nope", "amazon-bedrock")
    assert not AuditLog.objects.filter(action="ai_core.provider_upstreams_set").exists()


def test_admin_shows_upstreams_read_only():
    assert "upstream_providers" in admin_site._registry[ModelProvider].readonly_fields

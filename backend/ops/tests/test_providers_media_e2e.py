"""Phase 19 closeout e2e (across `ai_core`, `approvals`, `tools.purge`,
`media`, `voice` and `audit`, so it lives in `ops`). No test reaches a
provider: OpenAI-compatible rows are served by the REAL
`OpenAICompatibleAdapter` over an `httpx.MockTransport` (`Providers`
below: one scripted answer per host, every request recorded), and the
voice rows are the fake adapter. Every key is a placeholder value in a
test-only env var (CLAUDE.md rule 5, the Phase 19 no-live-calls policy).

1. chain fallback: the chain's primary fails, the secondary serves
   (`chain:1`), each attempt its own `ModelUsage` row under one `call_id`
   with exactly one final row; every entry failing ends in one final
   failure row; a provider past the failure threshold is skipped
   (`skipped:cooldown`) without a request;
2. 429 key-pool rotation: a pool set with the audited
   `set_provider_key_pool`; a 429 on slot 0 (with `Retry-After`) moves to
   slot 1 at once (no backoff sleep), the next call starts on slot 1, every
   slot cooling moves to the next provider; no key value in any row or
   audit row;
3. personal never local -> cloud (L2): a personal call whose local primary
   fails never reaches the personal-allowed cloud row (no request), with
   or without a chain; a non-personal call, and a personal call with a
   cloud primary, select as before (the owner's "stop Ollama" drill);
4. budget exhausted mid-chain: once the window cannot take a metered
   entry's worst case, the chain skips it (`skipped:budget:<name>`, no
   request) and the unmetered local entry serves; the window never ends
   over its limit;
5. image: a card over the approvals API -> owner approves on the web ->
   the local image server (mock) answers -> stored, served with `nosniff`
   and the sandbox CSP -> trash -> restore -> trash -> a `purge_trash`
   card -> approved -> gone; the active cloud image row is never asked;
6. voice: the owner picks a second voice over the web (one audit row),
   previews it, and the next voice turn's speech uses it
   (`preference:tr`); a company conversation keeps the route.
"""

import base64
import json
import math
from decimal import Decimal
from io import StringIO

import httpx
import pytest
from django.core.cache import cache
from django.core.management import call_command

from accounts.services import register_user
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.images import inspect, make_png
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from approvals.models import ApprovalRequest
from assistant.models import Conversation
from audit.models import AuditLog
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

PASSWORD = "Str0ngDevPass!42"
REQUESTS = "/api/v1/approvals/requests"
MEDIA = "/api/v1/media"
MESSAGES = [{"role": "user", "content": "x" * 40}]  # 10 estimated input tokens
CHAT = ModelProvider.Capability.CHAT
IMAGE = ModelProvider.Capability.IMAGE
TTS = ModelProvider.Capability.TTS

# Test-only env var names; values are placeholders, never keys.
KEY_ENV = "E2E_PROVIDER_API_KEY"
POOL_SLOT0 = "E2E_POOL_API_KEY"
POOL_SLOT1 = "E2E_POOL_API_KEY_1"
KEY_VALUES = {
    KEY_ENV: "placeholder-e2e-key-VALUE",
    POOL_SLOT0: "placeholder-slot0-VALUE",
    POOL_SLOT1: "placeholder-slot1-VALUE",
}

LOCAL_LLM = "http://127.0.0.1:11434/v1"
LOCAL_IMAGE = "http://127.0.0.1:8090/v1"


def cloud(host):
    return f"https://{host}/v1"


# --- the mock provider network --------------------------------------------


def chat_ok(text="ok", *, prompt_tokens=10, completion_tokens=20):
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-e2e",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    )


def unavailable():
    return httpx.Response(503, json={"error": {"message": "unavailable"}})


def rate_limited(retry_after="7"):
    return httpx.Response(
        429,
        headers={"retry-after": retry_after},
        json={"error": {"message": "Rate limit reached", "type": "rate_limit_error"}},
    )


class Providers:
    """The whole provider network: `answers[host]` is a callable
    `(request) -> httpx.Response`; every request is recorded (host, path,
    the Authorization header) so a test can prove which hosts were asked."""

    def __init__(self):
        self.answers = {}
        self.requests = []

    def __call__(self, request):
        host = request.url.host
        self.requests.append(
            {
                "host": host,
                "path": request.url.path,
                "auth": request.headers.get("authorization", ""),
            }
        )
        answer = self.answers.get(host)
        if answer is None:
            return httpx.Response(599, json={"error": {"message": f"unscripted host {host}"}})
        return answer(request)

    def hosts(self):
        return [r["host"] for r in self.requests]

    def reset(self):
        self.requests.clear()


@pytest.fixture
def providers(monkeypatch):
    network = Providers()
    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(network))
    return network


@pytest.fixture(autouse=True)
def e2e_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True  # the voice rows are fake
    settings.AI_MAX_RETRIES = 0
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    settings.AI_LOCAL_ONLY_PURPOSES = frozenset()
    settings.AI_PROVIDER_FAILURE_THRESHOLD = 3
    settings.AI_PROVIDER_COOLDOWN_SECONDS = 60
    settings.VOICE_TTS_ROUTES = {"tr": {}, "en": {}}
    settings.VOICE_TTS_PROVIDER_PARAMS = {}
    settings.VOICE_STT_LANGUAGE = "tr"
    for name, value in KEY_VALUES.items():
        monkeypatch.setenv(name, value)
    cache.clear()
    return settings


@pytest.fixture
def sleeps(monkeypatch):
    seen = []
    monkeypatch.setattr("ai_core.gateway.time.sleep", lambda seconds: seen.append(seconds))
    return seen


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password=PASSWORD, name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    def _committed():
        return django_capture_on_commit_callbacks(execute=True)

    return _committed


def chat_row(name, base_url, *, priority, local=False, allowed=False, **extra):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=extra.pop("capability", CHAT),
        model_id=f"{name}-model",
        api_key_env_var=extra.pop("api_key_env_var", KEY_ENV),
        base_url=base_url,
        locality=ModelProvider.Locality.LOCAL if local else ModelProvider.Locality.CLOUD,
        priority=priority,
        personal_data_allowed=allowed,
        **extra,
    )


def complete(owner, workspace, purpose="chat", **kwargs):
    return InferenceGateway().complete(
        purpose, MESSAGES, actor=owner, workspace=workspace, **kwargs
    )


def call_rows(usage):
    """Every attempt row of the call `usage` (the final row) belongs to."""
    return list(ModelUsage.objects.filter(call_id=usage.call_id).order_by("attempt", "created_at"))


def latest_final():
    return ModelUsage.objects.filter(is_final=True).latest("created_at")


def assert_no_key_values():
    dumped = json.dumps(
        [
            list(ModelUsage.objects.values()),
            list(AuditLog.objects.values("action", "metadata")),
        ],
        default=str,
    )
    for value in KEY_VALUES.values():
        assert value not in dumped


# --- 1. chain fallback ------------------------------------------------------


@pytest.mark.usefixtures("no_total_budget")
def test_chain_fallback_each_attempt_its_own_row(owner, workspace, providers, settings):
    chat_row("cloud-a", cloud("a.example.test"), priority=10)
    chat_row("cloud-b", cloud("b.example.test"), priority=20)
    chat_row("local-llm", LOCAL_LLM, priority=30, local=True, allowed=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud-a", "cloud-b", "local-llm"]}
    providers.answers = {
        "a.example.test": lambda r: unavailable(),
        "b.example.test": lambda r: chat_ok("from b"),
        "127.0.0.1": lambda r: chat_ok("from local"),
    }

    # The primary fails, the secondary serves.
    result = complete(owner, workspace)
    assert result.text == "from b"
    assert providers.hosts() == ["a.example.test", "b.example.test"]
    rows = call_rows(result.usage)
    assert [(r.provider.name, r.success, r.is_final, r.routing_reason) for r in rows] == [
        ("cloud-a", False, False, "chain:0"),
        ("cloud-b", True, True, "chain:1"),
    ]
    assert rows[0].error_type == "provider_error"
    assert result.usage.pk == rows[-1].pk  # the returned row is the final row
    assert ModelUsage.objects.filter(is_final=True).count() == 1

    # Every chain entry fails: one row per attempt, the last one final.
    providers.reset()
    providers.answers = {host: (lambda r: unavailable()) for host in providers.answers}
    with pytest.raises(GatewayError):
        complete(owner, workspace)
    assert providers.hosts() == ["a.example.test", "b.example.test", "127.0.0.1"]
    final = latest_final()
    assert not final.success and final.provider.name == "local-llm"
    assert [(r.provider.name, r.is_final) for r in call_rows(final)] == [
        ("cloud-a", False),
        ("cloud-b", False),
        ("local-llm", True),
    ]

    # cloud-a has now failed twice in a row; one more and it cools down.
    providers.reset()
    providers.answers["127.0.0.1"] = lambda r: chat_ok("from local")
    complete(owner, workspace)  # cloud-a's third failure, b fails, local serves
    providers.reset()
    result = complete(owner, workspace)
    assert "a.example.test" not in providers.hosts()  # skipped without a request
    assert {"provider": "cloud-a", "skipped": "cooldown"} in result.usage.context_report["attempts"]
    assert result.text == "from local"
    assert_no_key_values()


# --- 2. 429 key-pool rotation -----------------------------------------------


@pytest.mark.usefixtures("no_total_budget")
def test_a_429_rotates_the_key_pool_without_sleeping(owner, workspace, providers, settings, sleeps):
    # A real backoff and retry budget: the rotation must not use them.
    settings.AI_MAX_RETRIES = 2
    settings.AI_RETRY_BACKOFF_SECONDS = 5
    chat_row("cloud-pool", cloud("pool.example.test"), priority=10, api_key_env_var=POOL_SLOT0)
    chat_row("local-llm", LOCAL_LLM, priority=50, local=True, allowed=True)
    call_command("set_provider_key_pool", "cloud-pool", POOL_SLOT1, stdout=StringIO())
    assert ModelProvider.objects.get(name="cloud-pool").api_key_env_vars == [POOL_SLOT1]
    assert AuditLog.objects.filter(action="ai_core.provider_key_pool_changed").count() == 1

    limited = {f"Bearer {KEY_VALUES[POOL_SLOT0]}"}

    def pool(request):
        if request.headers.get("authorization") in limited:
            return rate_limited("7")
        return chat_ok("from slot")

    providers.answers = {
        "pool.example.test": pool,
        "127.0.0.1": lambda r: chat_ok("from local"),
    }

    # Slot 0 answers 429: slot 1 is tried at once, no backoff sleep.
    result = complete(owner, workspace)
    assert result.text == "from slot"
    assert [r["auth"] for r in providers.requests] == [
        f"Bearer {KEY_VALUES[POOL_SLOT0]}",
        f"Bearer {KEY_VALUES[POOL_SLOT1]}",
    ]
    rows = call_rows(result.usage)
    assert [
        (r.provider.name, r.error_type, r.context_report.get("key_slot"), r.is_final) for r in rows
    ] == [("cloud-pool", "rate_limit", 0, False), ("cloud-pool", "", 1, True)]
    assert sleeps == []

    # Sticky: slot 0 cools for its Retry-After, the next call starts on slot 1.
    providers.reset()
    complete(owner, workspace)
    assert [r["auth"] for r in providers.requests] == [f"Bearer {KEY_VALUES[POOL_SLOT1]}"]

    # Every slot cooling: the call moves to the next provider.
    limited.add(f"Bearer {KEY_VALUES[POOL_SLOT1]}")
    providers.reset()
    result = complete(owner, workspace)
    assert result.text == "from local"
    assert providers.hosts() == ["pool.example.test", "127.0.0.1"]
    assert result.usage.provider.name == "local-llm"
    assert result.usage.routing_reason == "fallback:1"
    assert sleeps == []
    assert_no_key_values()


# --- 3. personal never local -> cloud (L2) ----------------------------------


@pytest.mark.usefixtures("no_total_budget")
def test_a_personal_call_never_falls_back_from_local_to_cloud(
    owner, workspace, providers, settings
):
    """The owner's drill: stop Ollama. A personal chat fails closed; a
    non-personal chat falls back; every attempt is its own row."""
    chat_row("local-llm", LOCAL_LLM, priority=10, local=True, allowed=True)
    chat_row("cloud-allowed", cloud("cloud.example.test"), priority=20, allowed=True)
    providers.answers = {
        "127.0.0.1": lambda r: unavailable(),  # Ollama stopped
        "cloud.example.test": lambda r: chat_ok("from cloud"),
    }

    with pytest.raises(GatewayError):
        complete(owner, workspace, personal_data=True)
    assert providers.hosts() == ["127.0.0.1"]  # the cloud row was never asked
    final = latest_final()
    assert final.provider.name == "local-llm" and not final.success
    assert {"provider": "cloud-allowed", "skipped": "cloud_after_local"} in final.context_report[
        "attempts"
    ]

    # A chain cannot reintroduce it.
    settings.AI_ROUTING_CHAINS = {"chat": ["local-llm", "cloud-allowed"]}
    providers.reset()
    with pytest.raises(GatewayError):
        complete(owner, workspace, personal_data=True)
    assert providers.hosts() == ["127.0.0.1"]

    # Not personal: today's fallback, unchanged.
    providers.reset()
    result = complete(owner, workspace)
    assert result.text == "from cloud"
    assert providers.hosts() == ["127.0.0.1", "cloud.example.test"]
    assert [r.provider.name for r in call_rows(result.usage)] == ["local-llm", "cloud-allowed"]

    # A personal call whose primary is the personal-allowed cloud row (L1
    # only) serves exactly as before.
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud-allowed", "local-llm"]}
    providers.reset()
    result = complete(owner, workspace, personal_data=True)
    assert result.text == "from cloud"
    assert providers.hosts() == ["cloud.example.test"]
    assert_no_key_values()


# --- 4. budget exhausted mid-chain falls to local ---------------------------


def test_an_exhausted_budget_falls_through_the_chain_to_local(
    owner, workspace, providers, settings
):
    # Worst case of one cloud-a attempt: (10 in + 20 out) x 1000 USD/Mtok.
    chat_row(
        "cloud-a",
        cloud("a.example.test"),
        priority=10,
        input_price_per_mtok=Decimal("1000"),
        output_price_per_mtok=Decimal("1000"),
        max_output_tokens=20,
    )
    chat_row(
        "cloud-b",
        cloud("b.example.test"),
        priority=20,
        input_price_per_mtok=Decimal("2000"),
        output_price_per_mtok=Decimal("2000"),
        max_output_tokens=20,
    )
    chat_row("local-llm", LOCAL_LLM, priority=30, local=True, allowed=True)
    settings.AI_ROUTING_CHAINS = {"chat": ["cloud-a", "cloud-b", "local-llm"]}
    budget = AIBudget.objects.create(
        name="e2e-chat", purposes=["chat"], monthly_limit_usd=Decimal("0.05"), is_active=True
    )
    providers.answers = {
        "a.example.test": lambda r: chat_ok("from a", prompt_tokens=10, completion_tokens=20),
        "b.example.test": lambda r: chat_ok("from b"),
        "127.0.0.1": lambda r: chat_ok("from local"),
    }

    first = complete(owner, workspace)
    assert first.text == "from a" and first.usage.routing_reason == "chain:0"
    assert first.usage.estimated_cost == Decimal("0.030000")
    reserved = Decimal(str(first.usage.context_report["reserved_estimate_usd"]))
    assert math.isclose(reserved, Decimal("0.03"), rel_tol=0.01)

    # 0.03 spent of 0.05: neither cloud entry's worst case fits any more.
    providers.reset()
    second = complete(owner, workspace)
    assert second.text == "from local"
    assert providers.hosts() == ["127.0.0.1"]  # no cloud request at all
    assert second.usage.provider.name == "local-llm"
    assert second.usage.routing_reason == "chain:2"
    attempts = second.usage.context_report["attempts"]
    assert {"provider": "cloud-a", "skipped": f"budget:{budget.name}"} in attempts
    assert {"provider": "cloud-b", "skipped": f"budget:{budget.name}"} in attempts
    assert len(call_rows(second.usage)) == 1  # a skip writes no row
    spent = sum(ModelUsage.objects.filter(purpose="chat").values_list("estimated_cost", flat=True))
    assert spent <= budget.monthly_limit_usd
    assert not ModelUsage.objects.filter(error_type="in_flight").exists()
    assert_no_key_values()


# --- 5. image card -> approve -> stored -> trash -> restore -> purge --------


PNG = make_png(512, 512, (10, 20, 30))


def test_image_card_lifecycle_over_the_web(
    owner, workspace, providers, web_client, committed, settings
):
    chat_row(
        "image-local",
        LOCAL_IMAGE,
        priority=10,
        local=True,
        allowed=True,
        capability=IMAGE,
    )
    # An active, keyed cloud image row ahead by priority: a local card
    # must never ask it.
    chat_row(
        "cloud-image",
        cloud("images.example.test"),
        priority=0,
        capability=IMAGE,
        ceiling_price_per_image=Decimal("0.20"),
    )
    providers.answers = {
        "127.0.0.1": lambda r: httpx.Response(
            200, json={"created": 0, "data": [{"b64_json": base64.b64encode(PNG).decode()}]}
        ),
        "images.example.test": lambda r: httpx.Response(500),
    }
    client = web_client(owner)

    created = client.post(
        REQUESTS,
        {
            "workspace": str(workspace.id),
            "tool_name": "image_generate",
            "payload": {
                "arguments": {"prompt": "a lighthouse at dusk, watercolour", "size": "512x512"}
            },
        },
        format="json",
    )
    assert created.status_code == 201, created.content
    request_id = created.json()["id"]
    assert created.json()["status"] == ApprovalRequest.Status.PENDING
    assert providers.requests == []  # nothing runs before the decision

    with committed():
        approved = client.post(f"{REQUESTS}/{request_id}/approve", format="json")
    assert approved.status_code == 200, approved.content
    assert providers.hosts() == ["127.0.0.1"]
    assert providers.requests[0]["path"] == "/v1/images/generations"
    usage = ModelUsage.objects.get(purpose="image.generate", is_final=True)
    assert usage.success and usage.provider.name == "image-local"
    assert usage.estimated_cost == 0

    listed = client.get(f"{MEDIA}/images").json()["images"]
    assert len(listed) == 1 and listed[0]["approval_request_id"] == request_id
    image_id = listed[0]["id"]
    served = client.get(f"{MEDIA}/images/{image_id}")
    assert served.status_code == 200
    body = b"".join(served.streaming_content) if served.streaming else served.content
    assert body == PNG and inspect(body).content_type == "image/png"
    assert served["Content-Type"] == "image/png"
    assert served["X-Content-Type-Options"] == "nosniff"
    assert served["Content-Security-Policy"] == "default-src 'none'; sandbox"

    # Trash and restore are reversible; nothing is deleted.
    assert client.post(f"{MEDIA}/images/{image_id}/trash").status_code == 200
    assert client.get(f"{MEDIA}/images").json()["images"] == []
    trashed = client.get(f"{MEDIA}/images", {"trashed": "1"}).json()["images"]
    assert [t["id"] for t in trashed] == [image_id]
    assert client.post(f"{MEDIA}/images/{image_id}/restore").status_code == 200
    assert [i["id"] for i in client.get(f"{MEDIA}/images").json()["images"]] == [image_id]

    # Permanent removal only through a gated purge card.
    assert client.post(f"{MEDIA}/images/{image_id}/trash").status_code == 200
    purge = client.post(
        REQUESTS,
        {
            "workspace": str(workspace.id),
            "tool_name": "purge_trash",
            "payload": {"image_ids": [image_id]},
        },
        format="json",
    )
    assert purge.status_code == 201, purge.content
    assert client.get(f"{MEDIA}/images/{image_id}").status_code == 200  # still there
    with committed():
        decided = client.post(f"{REQUESTS}/{purge.json()['id']}/approve", format="json")
    assert decided.status_code == 200, decided.content
    assert client.get(f"{MEDIA}/images/{image_id}").status_code == 404

    actions = list(
        AuditLog.objects.filter(action__startswith="media.")
        .order_by("created_at")
        .values_list("action", flat=True)
    )
    assert actions == [
        "media.image_requested",
        "media.image_generated",
        "media.image_trashed",
        "media.image_restored",
        "media.image_trashed",
        "media.image_purged",
    ]
    assert "images.example.test" not in providers.hosts()
    for row in AuditLog.objects.filter(action__startswith="media."):
        assert "lighthouse" not in json.dumps(row.metadata, default=str)
    assert_no_key_values()


# --- 6. the owner's voice used by a voice turn ------------------------------


def tts_row(name, *, priority, language=""):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=TTS,
        model_id=f"{name}-model",
        priority=priority,
        personal_data_allowed=True,
        locality=ModelProvider.Locality.LOCAL,
        tts_language=language,
    )


def test_the_owner_picks_previews_and_hears_a_second_voice(owner, workspace, web_client):
    tts_row("fake-tts-local", priority=0)
    tts_row("voice-tts-tr-alt", priority=7, language="tr")
    conversation = Conversation.objects.create(workspace=workspace, created_by=owner)
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    firm_conversation = Conversation.objects.create(workspace=firm, created_by=owner)
    client = web_client(owner)

    def speak(conv):
        response = client.post(
            "/api/v1/voice/speech",
            {"conversation": str(conv.id), "text": "Merhaba.", "language": "tr"},
            format="json",
        )
        assert response.status_code == 200, response.content
        return ModelUsage.objects.filter(purpose="voice.tts").latest("created_at")

    # Before a choice: the route (priority order) speaks.
    assert speak(conversation).provider.name == "fake-tts-local"

    catalogue = client.get("/api/v1/voice/voices").json()["languages"]
    tr = next(entry for entry in catalogue if entry["language"] == "tr")
    assert {"fake-tts-local", "voice-tts-tr-alt"} <= {v["provider"] for v in tr["voices"]}

    preview = client.post(
        "/api/v1/voice/voices/preview",
        {"language": "tr", "provider": "voice-tts-tr-alt"},
        format="json",
    )
    assert preview.status_code == 200 and preview["Content-Type"] == "audio/wav"
    assert ModelUsage.objects.filter(purpose="voice.tts").latest("created_at").provider.name == (
        "voice-tts-tr-alt"
    )

    chosen = client.put(
        "/api/v1/voice/preferences",
        {"language": "tr", "provider": "voice-tts-tr-alt", "voice": ""},
        format="json",
    )
    assert chosen.status_code == 200, chosen.content
    changes = AuditLog.objects.filter(action="voice.preference_changed")
    assert changes.count() == 1
    assert changes.get().metadata["provider"] == "voice-tts-tr-alt"

    before = AuditLog.objects.count()
    usage = speak(conversation)
    assert usage.provider.name == "voice-tts-tr-alt"
    assert usage.routing_reason == "preference:tr"
    assert usage.context_report["tts_preference"] == "voice-tts-tr-alt"
    assert AuditLog.objects.count() == before  # an utterance is never audited

    # The personal choice never crosses into a company conversation.
    assert speak(firm_conversation).provider.name == "fake-tts-local"

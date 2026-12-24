"""Phase 22 branch 2 fixtures: one local and one cloud model row behind a
recording adapter (no network, no key), and the message route."""

import json
import threading
from decimal import Decimal

import pytest

from ai_core.adapters.base import AdapterError, AdapterResult
from ai_core.models import ModelProvider, ModelUsage, PromptTemplate, PromptVersion
from assistant import attachment_turns
from assistant.models import Conversation

KEY_ENV = "FRIDAY_TEST_ATTACHMENT_KEY"
ANSWER = "Bu bir örnek yanıt."
CHAT_INTENT = json.dumps({"version": 1, "intent": "chat"})


def make_row(name, *, local, priority=1, vision=True, allowed=None, **extra):
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "capability": ModelProvider.Capability.CHAT,
        "model_id": f"{name}-model",
        "api_key_env_var": KEY_ENV,
        "base_url": "http://127.0.0.1:11434/v1" if local else "https://cloud.example.test/v1",
        "locality": ModelProvider.Locality.LOCAL if local else ModelProvider.Locality.CLOUD,
        "personal_data_allowed": local if allowed is None else allowed,
        "supports_vision": vision,
    }
    if not local:
        fields["input_price_per_mtok"] = fields["output_price_per_mtok"] = Decimal("1.0")
    fields.update(extra)
    return ModelProvider.objects.create(name=name, priority=priority, **fields)


class Models:
    """Every provider double of a test: what each row received, in order."""

    def __init__(self):
        self.calls = []
        self.answer = ANSWER
        self.errors = {}  # row name -> adapter error_type
        self.before_answer = lambda call: None

    def of(self, purpose):
        return [call for call in self.calls if call["purpose"] == purpose]

    def adapter_for(self, provider, **kwargs):
        models = self

        class Double:
            def _receive(self, messages, params, purpose, **extra):
                call = {
                    "row": provider.name,
                    "purpose": purpose,
                    "messages": messages,
                    "params": params,
                    "read_timeout": kwargs["read_timeout"],
                    **extra,
                }
                models.calls.append(call)
                models.before_answer(call)
                if provider.name in models.errors:
                    raise AdapterError(models.errors[provider.name], retryable=True)
                text = CHAT_INTENT if purpose == "router.intent" else models.answer
                return AdapterResult(
                    text=text, input_tokens=10, output_tokens=2, finish_reason="stop"
                )

            def complete(self, messages, params, *, purpose="", images=()):
                return self._receive(messages, params, purpose, stream=False, images=images)

            def stream(self, messages, params, *, purpose=""):
                result = self._receive(messages, params, purpose, stream=True, images=())
                yield from result.text.split(" ")
                return result

        return Double()


@pytest.fixture
def models(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-not-a-key")
    recorder = Models()
    monkeypatch.setattr("ai_core.gateway.get_adapter", recorder.adapter_for)
    for name in ("friday_system", "friday_router_intent"):
        template, _ = PromptTemplate.objects.get_or_create(name=name, defaults={"purpose": "x"})
        if template.active_version_id is None:
            template.active_version = PromptVersion.objects.create(
                template=template, version=1, content="You are Friday."
            )
            template.save(update_fields=["active_version"])
    return recorder


@pytest.fixture
def inline(monkeypatch):
    """The helper thread's work runs inside `start()`, on the test's own
    connection, so a test needs no committed rows. The thread itself is
    covered by test_attachment_relay.py."""

    class Inline:
        def __init__(self, *, target, args, **_):
            self.start = lambda: target(*args)

    class Threading:
        Event = threading.Event
        Thread = Inline

    monkeypatch.setattr(attachment_turns, "threading", Threading)
    monkeypatch.setattr(attachment_turns.connections, "close_all", lambda: None)


@pytest.fixture
def conversation(owner, workspace):
    return Conversation.objects.create(workspace=workspace, created_by=owner)


def reference(row, cloud=False):
    return {"id": str(getattr(row, "pk", row)), "cloud_allowed": cloud}


def url(conversation):
    return f"/api/v1/ai/conversations/{conversation.pk}/messages"


def send(client, conversation, *references, content="Bu ne?", ack=True, **body):
    body = {"content": content, "attachments": list(references), **body}
    if ack:
        body["acknowledge_private"] = True
    return client.post(url(conversation), body, format="json")


def events(response):
    assert response.status_code == 200, response.content
    raw = b"".join(response.streaming_content)
    return [json.loads(part[6:]) for part in raw.split(b"\n\n") if part.startswith(b"data: ")]


def answer_usage():
    """The usage rows of the answer itself (building the context may add
    retrieval rows, as for any chat turn)."""
    return ModelUsage.objects.filter(purpose__in=["chat.vision", "chat.document"])

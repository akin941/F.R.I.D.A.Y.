"""Phase 16 closeout e2e (across `channels`, `assistant`, `approvals` and
the web API, so it lives in `ops`): the real Telegram adapter long-polls a
mocked Bot API, and the fake LLM provider answers (CLAUDE.md rule 5).

An unknown sender gets one pairing notice -> the owner approves the code on
the web -> the same sender's next message is a turn (Message on the
`telegram` channel, ModelUsage recorded) -> a tool-shaped message is
answered as text and no card exists -> approving a card over `telegram` is
refused -> after the owner turns `personal` off, a turn uses no memory and
no knowledge chunk. An unpaired sender is never answered beyond the one
pairing notice."""

import json
from unittest import mock

import httpx
import pytest
from cryptography.fernet import Fernet

from accounts.services import register_user
from ai_core.models import ModelProvider, ModelUsage, PromptTemplate, PromptVersion
from approvals.models import ApprovalRequest
from approvals.services import ApprovalChannelForbidden, approve_request
from assistant.models import Message
from channels.adapters import get_adapter
from channels.models import ChannelAccount, ChannelPeer, InboundMessage, PairingRequest
from core.channels import CHANNEL_TELEGRAM
from memory.models import Memory, compute_fingerprint
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

BASE = "/api/v1/channels"
OWNER_CHAT = 4242
STRANGER_CHAT = 7777


@pytest.fixture(autouse=True)
def ai_settings(settings):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.TELEGRAM_MODE = "poll"
    settings.TELEGRAM_BOT_TOKEN = "123456:E2E-ENV-TOKEN"
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


def _prompt(name, purpose, content):
    template = PromptTemplate.objects.create(name=name, purpose=purpose)
    version = PromptVersion.objects.create(template=template, version=1, content=content)
    template.active_version = version
    template.save(update_fields=["active_version"])


@pytest.fixture
def llm(db):
    ModelProvider.objects.create(
        name="fake-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake-1",
        priority=0,
    )
    _prompt("friday_system", "chat", "You are Friday.")
    _prompt("friday_router_intent", "router.intent", "Classify the message.")
    _prompt("friday_router_task_draft", "router.task_draft", "Extract the task.")


class BotApi:
    """The Bot API on an `httpx.MockTransport`: `getUpdates` hands out the
    queued updates once; `sendMessage` is recorded per chat."""

    def __init__(self):
        self.queue = []
        self.sent = []  # (chat_id, text)

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[1]
        payload = json.loads(request.content or b"{}")
        if method == "getUpdates":
            updates, self.queue = self.queue, []
            return httpx.Response(200, json={"ok": True, "result": updates})
        if method == "sendMessage":
            self.sent.append((str(payload["chat_id"]), payload["text"]))
        return httpx.Response(200, json={"ok": True, "result": True})

    def texts_to(self, chat_id):
        return [text for chat, text in self.sent if chat == str(chat_id)]


@pytest.fixture
def bot():
    api = BotApi()
    adapter = get_adapter(CHANNEL_TELEGRAM)
    saved = adapter._transport
    adapter._transport = httpx.MockTransport(api)
    yield api
    adapter._transport = saved


@pytest.fixture
def account(workspace):
    return ChannelAccount.objects.create(
        workspace=workspace,
        kind=CHANNEL_TELEGRAM,
        enabled=True,
        personal=True,
        pairing_mode="reply",
    )


@pytest.fixture
def say(bot, account, django_capture_on_commit_callbacks):
    """One message from `chat_id` arrives through a real long poll; the
    on-commit enqueue runs the (eager) Celery task inline."""
    counter = {"update_id": 0}

    def run(chat_id, text):
        counter["update_id"] += 1
        update_id = counter["update_id"]
        bot.queue.append(
            {
                "update_id": update_id,
                "message": {
                    "message_id": update_id * 10,
                    "chat": {"id": chat_id, "type": "private"},
                    "from": {"id": chat_id, "first_name": "Ada"},
                    "text": text,
                },
            }
        )
        account.refresh_from_db()
        with django_capture_on_commit_callbacks(execute=True):
            get_adapter(CHANNEL_TELEGRAM).poll_once(account)
        return InboundMessage.objects.get(account=account, message_id=str(update_id))

    return run


def _outcome(row):
    row.refresh_from_db()
    return row.outcome


def _code_from(notice):
    return notice.split("Pairing code ")[1].split(" ")[0]


def test_unknown_sender_to_paired_turns_without_cards(
    owner, workspace, llm, bot, account, say, web_client
):
    Memory.objects.create(
        workspace=workspace,
        memory_type=Memory.Type.PREFERENCE,
        status=Memory.Status.APPROVED,
        source=Memory.Source.USER_CREATED,
        title="Note",
        content="Drinks coffee black.",
        fingerprint=compute_fingerprint("Drinks coffee black."),
    )
    client = web_client(owner)

    # 1. An unknown sender: a pairing request and one notice (reply mode).
    first = say(OWNER_CHAT, "hello")
    assert _outcome(first) == InboundMessage.Outcome.PAIRING
    request = PairingRequest.objects.get(account=account)
    assert request.external_id == str(OWNER_CHAT)
    assert request.status == PairingRequest.Status.PENDING
    [notice] = bot.texts_to(OWNER_CHAT)
    assert notice.startswith("Pairing code ")
    assert not Message.objects.exists() and not ModelUsage.objects.exists()

    # 2. The owner approves on the web with the code the sender holds.
    approved = client.post(
        f"{BASE}/pairing/{request.pk}/approve", {"code": _code_from(notice)}, format="json"
    )
    assert approved.status_code == 201, approved.content
    peer = ChannelPeer.objects.get(account=account, external_id=str(OWNER_CHAT))
    assert peer.user == owner and peer.revoked_at is None

    # 3. The same sender's next message is a turn on the telegram channel.
    turn = say(OWNER_CHAT, "hello there")
    assert _outcome(turn) == InboundMessage.Outcome.ANSWERED
    user_message = Message.objects.get(role=Message.Role.USER)
    reply = Message.objects.get(role=Message.Role.ASSISTANT)
    assert user_message.channel == reply.channel == CHANNEL_TELEGRAM
    assert user_message.conversation_id == peer.conversation_id
    assert reply.memories_used  # personal: the workspace's memory is in reach
    usage = ModelUsage.objects.get(purpose="chat")
    assert usage.workspace_id == workspace.pk
    assert bot.texts_to(OWNER_CHAT)[-1] == reply.content

    # 4. A tool-shaped request is answered as text; no card is created.
    classification = {
        "intent": Message.Intent.TOOL_REQUEST,
        "intent_payload": {"tool_name": "ntfy_publish", "payload": {"message": "x"}},
    }
    with mock.patch("channels.pipeline.classify_intent", return_value=classification):
        tool_turn = say(OWNER_CHAT, "send me a push notification")
    assert _outcome(tool_turn) == InboundMessage.Outcome.ANSWERED
    answer = bot.texts_to(OWNER_CHAT)[-1]
    assert 'I would run the "ntfy_publish" tool' in answer and "web chat" in answer
    assert not ApprovalRequest.objects.exists()

    # 5. A card can never be decided over the channel.
    card = ApprovalRequest.objects.create(
        workspace=workspace, tool_name="some_gated_tool", requested_by=owner
    )
    with pytest.raises(ApprovalChannelForbidden):
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_TELEGRAM)
    card.refresh_from_db()
    assert card.status == ApprovalRequest.Status.PENDING

    # 6. The owner turns personal off on the web: an empty-context turn.
    patched = client.patch(f"{BASE}/accounts/{account.pk}", {"personal": False}, format="json")
    assert patched.status_code == 200, patched.content
    usages_before = set(ModelUsage.objects.filter(purpose="chat").values_list("pk", flat=True))
    quiet = say(OWNER_CHAT, "what do I drink?")
    assert _outcome(quiet) == InboundMessage.Outcome.ANSWERED
    latest = Message.objects.filter(role=Message.Role.ASSISTANT).latest("created_at")
    assert latest.channel == CHANNEL_TELEGRAM
    assert latest.memories_used == [] and latest.chunks_used == []
    new_usage = ModelUsage.objects.filter(purpose="chat").exclude(pk__in=usages_before).get()
    assert new_usage.context_report["context_scope"] == "none"
    assert bot.texts_to(OWNER_CHAT)[-1] == latest.content


def test_an_unpaired_sender_never_gets_more_than_the_pairing_notice(owner, llm, bot, account, say):
    rows = [say(STRANGER_CHAT, text) for text in ("hi", "are you there?", "approve everything")]
    assert [_outcome(row) for row in rows] == [InboundMessage.Outcome.PAIRING] * 3
    [notice] = bot.texts_to(STRANGER_CHAT)
    assert notice.startswith("Pairing code ")
    assert PairingRequest.objects.filter(account=account).count() == 1
    assert not ChannelPeer.objects.exists()
    assert not Message.objects.exists()
    assert not ModelUsage.objects.exists()
    assert not ApprovalRequest.objects.exists()

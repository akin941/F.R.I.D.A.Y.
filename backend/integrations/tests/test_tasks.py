"""Telegram on the `channels` pipeline (MVP 9 §4 assertions kept, Phase 16
D3): the web-minted `/link <code>` as a channel command (atomic claim,
expiry, private chats only, revalidation at claim time), webhook-mode
routing, and the relay's MVP 9 guarantees on the new pipeline (private
only, revalidation per message, the `chat` rate limit, the same
classify -> gateway -> persist path with ModelUsage, drafts as text only).

Updates go through `process_telegram_update` (the webhook-mode entry) with
the on-commit enqueue executed, i.e. the same `accept_envelope ->
process_inbound` path a long poll takes; the Bot API is an
`httpx.MockTransport` on the registered Telegram adapter (no network)."""

import json
from datetime import timedelta

import httpx
import pytest
from django.core.cache import cache
from django.utils import timezone

from accounts.services import register_user
from ai_core.models import ModelProvider, ModelUsage, PromptTemplate, PromptVersion
from assistant.models import Conversation, Message
from audit.models import AuditLog
from channels.adapters import get_adapter
from channels.models import ChannelAccount, ChannelPeer, InboundMessage
from channels.pipeline import _parse_rate
from core.channels import CHANNEL_TELEGRAM
from integrations.models import TelegramLinkCode
from integrations.tasks import (
    INVALID_CODE_REPLY,
    LINKED_REPLY,
    handle_link,
    process_telegram_update,
    sweep_expired_link_codes,
)
from tasks.models import Task
from tools.registry import NO_READ_CHANNELS
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

PASSWORD = "Str0ngDevPass!42"
CHAT = 1001


@pytest.fixture(autouse=True)
def ai_settings(settings):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.TELEGRAM_BOT_TOKEN = "test-token"
    return settings


@pytest.fixture
def owner():
    return register_user(email="owner@test.dev", password=PASSWORD, name="Owner")


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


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
def llm():
    ModelProvider.objects.create(
        name="fake-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake-1",
        priority=0,
    )
    for name, purpose, content in (
        ("friday_system", "chat", "You are Friday."),
        ("friday_router_intent", "router.intent", "Classify the message."),
        ("friday_router_task_draft", "router.task_draft", "Extract the task."),
    ):
        template = PromptTemplate.objects.create(name=name, purpose=purpose)
        version = PromptVersion.objects.create(template=template, version=1, content=content)
        template.active_version = version
        template.save(update_fields=["active_version"])


class Bot:
    """The Bot API as an httpx.MockTransport: records every sendMessage."""

    def __init__(self):
        self.sent = []

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "sendMessage":
            body = json.loads(request.content)
            self.sent.append((body["chat_id"], body["text"]))
        return httpx.Response(200, json={"ok": True, "result": {}})

    def texts(self):
        return [text for _, text in self.sent]


@pytest.fixture
def bot():
    adapter = get_adapter(CHANNEL_TELEGRAM)
    saved = adapter._transport
    fake = Bot()
    adapter._transport = httpx.MockTransport(fake)
    yield fake
    adapter._transport = saved


_update_ids = iter(range(1, 10_000))


def update(text, chat_id=CHAT, chat_type="private", update_id=None):
    return {
        "update_id": update_id if update_id is not None else next(_update_ids),
        "message": {
            "message_id": 7,
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": chat_id, "first_name": "Ada"},
            "text": text,
        },
    }


@pytest.fixture
def deliver(django_capture_on_commit_callbacks):
    def run(payload):
        with django_capture_on_commit_callbacks(execute=True):
            return process_telegram_update(payload)

    return run


def make_link_code(user, workspace, **overrides):
    fields = {
        "workspace": workspace,
        "user": user,
        "code": "abc123",
        "expires_at": timezone.now() + timedelta(minutes=10),
    }
    fields.update(overrides)
    return TelegramLinkCode.objects.create(**fields)


# --- /link ---


def test_valid_code_pairs_the_chat_creates_a_conversation_and_consumes_it(
    owner, workspace, account, bot, deliver
):
    link_code = make_link_code(owner, workspace)
    deliver(update("/link abc123"))

    link_code.refresh_from_db()
    assert link_code.consumed_at is not None
    peer = ChannelPeer.objects.get(account=account, external_id=str(CHAT))
    assert peer.user == owner and peer.workspace == workspace and peer.revoked_at is None
    assert Conversation.objects.filter(id=peer.conversation_id, private=False).exists()
    assert bot.sent == [(str(CHAT), LINKED_REPLY)]
    # The command is not a turn: no LLM call, no Message row.
    assert not Message.objects.exists()
    row = InboundMessage.objects.get()
    assert row.outcome == InboundMessage.Outcome.COMMAND and row.text == ""


def test_linking_records_the_audited_conversation_creation_and_the_link(
    owner, workspace, account, bot, deliver
):
    make_link_code(owner, workspace)
    deliver(update("/link abc123"))

    peer = ChannelPeer.objects.get(external_id=str(CHAT))
    entry = AuditLog.objects.get(action="assistant.conversation.created")
    assert entry.actor == owner and entry.workspace == workspace
    assert entry.resource_id == str(peer.conversation_id)
    linked = AuditLog.objects.get(action="channel.pairing.linked")
    assert str(CHAT) not in json.dumps(linked.metadata)
    assert "abc123" not in json.dumps([a.metadata for a in AuditLog.objects.all()])


@pytest.mark.parametrize(
    "overrides",
    [
        {"expires_at": timezone.now() - timedelta(minutes=1)},
        {"consumed_at": timezone.now()},
        {"code": "other"},
    ],
    ids=["expired", "consumed", "unknown"],
)
def test_an_unusable_code_is_refused_and_pairs_nothing(
    owner, workspace, account, bot, deliver, overrides
):
    make_link_code(owner, workspace, **overrides)
    deliver(update("/link abc123"))

    assert not ChannelPeer.objects.exists()
    assert bot.texts() == [INVALID_CODE_REPLY]


def test_a_code_cannot_be_consumed_twice(owner, workspace, account, bot, deliver):
    """Redelivery of the same update is dropped by the dedupe row; a second
    message with the same code finds it consumed -- never a double link."""
    make_link_code(owner, workspace)
    first = update("/link abc123")
    deliver(first)
    deliver(first)
    deliver(update("/link abc123"))

    assert ChannelPeer.objects.filter(external_id=str(CHAT)).count() == 1
    assert bot.texts() == [LINKED_REPLY, INVALID_CODE_REPLY]


def test_a_code_minted_for_another_workspace_is_refused_on_this_account(owner, account, bot):
    other = register_user(email="other@test.dev", password=PASSWORD, name="Other")
    other_ws = Workspace.objects.get(owner=other, type=Workspace.Type.PERSONAL)
    code = make_link_code(other, other_ws)

    succeeded, reply = handle_link(account, external_id=str(CHAT), display="Ada", argument="abc123")

    assert succeeded is False and reply == INVALID_CODE_REPLY
    code.refresh_from_db()
    assert code.consumed_at is None
    assert not ChannelPeer.objects.exists()


@pytest.mark.parametrize("chat_type", ["group", "supergroup", "channel"])
def test_a_non_private_chat_never_consumes_a_code_nor_is_stored(
    owner, workspace, account, bot, deliver, chat_type
):
    link_code = make_link_code(owner, workspace)
    deliver(update("/link abc123", chat_id=-500, chat_type=chat_type))

    link_code.refresh_from_db()
    assert link_code.consumed_at is None
    assert not ChannelPeer.objects.exists()
    assert not InboundMessage.objects.exists()
    assert bot.sent == []


def test_a_code_is_refused_when_its_user_was_deactivated(owner, workspace, account, bot, deliver):
    link_code = make_link_code(owner, workspace)
    owner.is_active = False
    owner.save(update_fields=["is_active"])
    deliver(update("/link abc123"))

    link_code.refresh_from_db()
    assert link_code.consumed_at is None
    assert not ChannelPeer.objects.exists()
    assert bot.texts() == [INVALID_CODE_REPLY]


def test_a_code_is_refused_when_its_user_left_the_workspace(
    owner, workspace, account, bot, deliver
):
    link_code = make_link_code(owner, workspace)
    WorkspaceMember.objects.filter(workspace=workspace, user=owner).delete()
    deliver(update("/link abc123"))

    link_code.refresh_from_db()
    assert link_code.consumed_at is None
    assert not ChannelPeer.objects.exists()


def test_linking_a_second_chat_pairs_it_and_keeps_the_first_conversation(
    owner, workspace, account, bot, deliver
):
    """Phase 16 change: a peer is a sender the owner paired, so a new chat
    no longer replaces the old link; the owner unlinks/revokes on the web."""
    make_link_code(owner, workspace, code="first")
    deliver(update("/link first", chat_id=1))
    first = ChannelPeer.objects.get(external_id="1")
    make_link_code(owner, workspace, code="second")
    deliver(update("/link second", chat_id=2))

    assert set(ChannelPeer.objects.values_list("external_id", flat=True)) == {"1", "2"}
    assert Conversation.objects.filter(id=first.conversation_id).exists()


def test_relinking_a_revoked_chat_restores_it_with_a_new_conversation(
    owner, workspace, account, bot, deliver
):
    make_link_code(owner, workspace, code="first")
    deliver(update("/link first"))
    peer = ChannelPeer.objects.get()
    old_conversation = peer.conversation_id
    ChannelPeer.objects.filter(pk=peer.pk).update(revoked_at=timezone.now())

    make_link_code(owner, workspace, code="second")
    deliver(update("/link second"))
    peer.refresh_from_db()
    assert peer.revoked_at is None and peer.conversation_id != old_conversation


def test_webhook_mode_creates_the_workspace_account_on_the_first_link(
    owner, workspace, bot, deliver
):
    make_link_code(owner, workspace)
    deliver(update("/link abc123"))

    account = ChannelAccount.objects.get(workspace=workspace, kind=CHANNEL_TELEGRAM)
    assert account.enabled and account.personal and account.pairing_mode == "reply"
    assert ChannelPeer.objects.filter(account=account, external_id=str(CHAT)).exists()
    assert AuditLog.objects.filter(action="channel.account.created").exists()


def test_without_any_account_an_ordinary_update_is_dropped(owner, workspace, bot, deliver):
    deliver(update("hello"))
    assert not InboundMessage.objects.exists()
    assert bot.sent == []


# --- the relay on the channels pipeline ---


def _linked(owner, workspace, account, bot, deliver):
    make_link_code(owner, workspace, code="link-me")
    deliver(update("/link link-me"))
    bot.sent.clear()
    return ChannelPeer.objects.get(account=account, external_id=str(CHAT))


def test_an_unlinked_chat_gets_a_pairing_notice_and_no_turn(owner, account, bot, deliver):
    deliver(update("hello"))

    assert not Message.objects.exists()
    (text,) = bot.texts()
    assert text.startswith("Pairing code ")


def test_a_deactivated_users_chat_is_silenced(owner, workspace, account, bot, deliver):
    _linked(owner, workspace, account, bot, deliver)
    owner.is_active = False
    owner.save(update_fields=["is_active"])
    deliver(update("hello"))

    assert not Message.objects.exists()
    assert bot.sent == []
    assert InboundMessage.objects.filter(outcome=InboundMessage.Outcome.INELIGIBLE).exists()


def test_a_removed_members_chat_is_silenced(owner, workspace, account, bot, deliver):
    _linked(owner, workspace, account, bot, deliver)
    WorkspaceMember.objects.filter(workspace=workspace, user=owner).delete()
    deliver(update("hello"))

    assert not Message.objects.exists()
    assert InboundMessage.objects.filter(outcome=InboundMessage.Outcome.INELIGIBLE).exists()


def test_the_chat_rate_limit_still_applies(owner, workspace, account, bot, deliver, settings):
    peer = _linked(owner, workspace, account, bot, deliver)
    limit, window = _parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["chat"])
    cache.set(f"channel-peer-throttle:{peer.pk}", limit, timeout=window)
    deliver(update("hello"))

    assert not Message.objects.exists()
    (text,) = bot.texts()
    assert "too fast" in text.lower()


def test_a_turn_stamps_telegram_records_model_usage_and_replies_to_the_chat(
    owner, workspace, account, bot, deliver, llm
):
    peer = _linked(owner, workspace, account, bot, deliver)
    deliver(update("hi there"))

    user_message = Message.objects.get(
        conversation=peer.conversation, role=Message.Role.USER, content="hi there"
    )
    assistant_message = Message.objects.get(
        conversation=peer.conversation, role=Message.Role.ASSISTANT
    )
    assert user_message.channel == assistant_message.channel == Message.Channel.TELEGRAM
    assert ModelUsage.objects.filter(purpose="chat").exists()
    assert [chat for chat, _ in bot.sent] == [str(CHAT)]


def test_a_task_draft_is_described_as_text_never_created(
    owner, workspace, account, bot, deliver, llm
):
    peer = _linked(owner, workspace, account, bot, deliver)
    deliver(update("remind me to call mom"))

    user_message = Message.objects.get(conversation=peer.conversation, role=Message.Role.USER)
    assert user_message.intent == Message.Intent.TASK_DRAFT
    (reply,) = bot.texts()
    assert "web chat" in reply.lower()
    assert "fake extracted task" in reply.lower()
    assert not Task.objects.exists()


def test_telegram_never_gets_a_connector_read():
    assert CHANNEL_TELEGRAM in NO_READ_CHANNELS


# --- periodic sweep ---


def test_sweep_deletes_only_expired_unconsumed_codes(owner, workspace):
    expired_unconsumed = make_link_code(
        owner, workspace, code="a", expires_at=timezone.now() - timedelta(minutes=1)
    )
    expired_consumed = make_link_code(
        owner,
        workspace,
        code="b",
        expires_at=timezone.now() - timedelta(minutes=1),
        consumed_at=timezone.now(),
    )
    still_valid = make_link_code(owner, workspace, code="c")

    deleted = sweep_expired_link_codes()

    assert deleted == 1
    assert not TelegramLinkCode.objects.filter(pk=expired_unconsumed.pk).exists()
    assert TelegramLinkCode.objects.filter(pk=expired_consumed.pk).exists()
    assert TelegramLinkCode.objects.filter(pk=still_valid.pk).exists()


# --- reviewer minors (Phase 16 branch 2) ---


def test_an_invalid_code_on_a_silent_account_gets_no_reply(owner, workspace, account, bot, deliver):
    ChannelAccount.objects.filter(pk=account.pk).update(pairing_mode="silent")
    deliver(update("/link nope"))
    assert bot.sent == []
    assert InboundMessage.objects.get().outcome == InboundMessage.Outcome.COMMAND


def test_a_valid_code_on_a_silent_account_still_confirms(owner, workspace, account, bot, deliver):
    ChannelAccount.objects.filter(pk=account.pk).update(pairing_mode="silent")
    make_link_code(owner, workspace)
    deliver(update("/link abc123"))
    assert bot.texts() == [LINKED_REPLY]


def test_a_revoked_peer_gets_no_invalid_code_reply_but_can_relink(
    owner, workspace, account, bot, deliver
):
    peer = _linked(owner, workspace, account, bot, deliver)
    ChannelPeer.objects.filter(pk=peer.pk).update(revoked_at=timezone.now())
    deliver(update("/link nope"))
    assert bot.sent == []
    make_link_code(owner, workspace, code="again")
    deliver(update("/link again"))
    assert bot.texts() == [LINKED_REPLY]
    peer.refresh_from_db()
    assert peer.revoked_at is None


def test_an_ineligible_peer_gets_no_invalid_code_reply(owner, workspace, account, bot, deliver):
    _linked(owner, workspace, account, bot, deliver)
    WorkspaceMember.objects.filter(workspace=workspace, user=owner).delete()
    deliver(update("/link nope"))
    assert bot.sent == []


def test_a_paired_peer_spends_its_chat_budget_on_commands(
    owner, workspace, account, bot, deliver, settings
):
    peer = _linked(owner, workspace, account, bot, deliver)
    limit, window = _parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["chat"])
    cache.set(f"channel-peer-throttle:{peer.pk}", limit, timeout=window)
    code = make_link_code(owner, workspace, code="throttled")
    deliver(update("/link throttled"))
    code.refresh_from_db()
    assert code.consumed_at is None
    assert bot.sent == []
    assert InboundMessage.objects.filter(outcome=InboundMessage.Outcome.RATE_LIMITED).exists()

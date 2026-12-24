"""The Telegram adapter (Phase 16 D3): long polling with the cursor in
`ChannelAccount.state`, private chats only, the token from the vault with
the env fallback, sendMessage chunked at 4096, closed error codes that never
carry the token. The Bot API is an `httpx.MockTransport`; no network."""

import json
import logging

import httpx
import pytest
from cryptography.fernet import Fernet

from audit.models import AuditLog
from channels.adapters import SendFailed
from channels.adapters.telegram import (
    POLL_TIMEOUT_SECONDS,
    STATE_OFFSET_KEY,
    TELEGRAM_MESSAGE_LIMIT,
    TelegramAdapter,
    TelegramError,
    bot_token,
    normalize_update,
)
from channels.models import ChannelPeer, InboundMessage
from channels.tests.helpers import pair
from connectors.credentials import create_credential
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db

TOKEN = "123456:VAULT-TOKEN-CANARY"
ENV_TOKEN = "999:ENV-TOKEN-CANARY"


class FakeBotApi:
    """Records each call as (token, method, payload); answers getUpdates
    from `updates` (once), everything else `{"ok": true}`."""

    def __init__(self, updates=None, status=200, body=None, error=None):
        self.calls = []
        self.updates = list(updates or [])
        self.status = status
        self.body = body
        self.error = error

    def __call__(self, request):
        _, token_part, method = request.url.path.split("/")
        payload = json.loads(request.content or b"{}")
        self.calls.append((token_part.removeprefix("bot"), method, payload))
        if self.error is not None:
            raise self.error
        if self.body is not None or self.status != 200:
            return httpx.Response(self.status, json=self.body or {"ok": False})
        if method == "getUpdates":
            updates, self.updates = self.updates, []
            return httpx.Response(200, json={"ok": True, "result": updates})
        return httpx.Response(200, json={"ok": True, "result": True})

    def methods(self):
        return [method for _, method, _ in self.calls]


def adapter_for(api):
    return TelegramAdapter(transport=httpx.MockTransport(api))


def private(update_id, text="hello", chat_id=42, chat_type="private"):
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id * 10,
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": chat_id, "first_name": "Ada", "last_name": "L."},
            "text": text,
        },
    }


@pytest.fixture(autouse=True)
def env_token(settings):
    settings.TELEGRAM_BOT_TOKEN = ENV_TOKEN
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    return settings


def store_vault_token(owner, workspace, value=TOKEN):
    create_credential(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        connector="channel_telegram",
        name="bot_token",
        kind="bearer",
        value=value,
    )


# --- normalisation ---


def test_a_private_text_message_becomes_an_envelope():
    envelope = normalize_update(private(5, text="hi", chat_id=42))
    assert envelope.external_id == "42"
    assert envelope.message_id == "5"
    assert envelope.text == "hi"
    assert envelope.is_direct is True
    assert envelope.display == "Ada L."


@pytest.mark.parametrize(
    "update",
    [
        private(1, chat_type="group"),
        private(1, chat_type="supergroup"),
        private(1, chat_type="channel"),
        private(1, text=""),
        {"update_id": 1, "edited_message": private(1)["message"]},
        {"update_id": 1, "message": {"chat": {"id": 1, "type": "private"}, "sticker": {}}},
        {"update_id": "1", "message": private(1)["message"]},
        {"update_id": 1, "message": {"chat": {"id": "1", "type": "private"}, "text": "x"}},
        "not-a-dict",
    ],
)
def test_anything_but_a_private_text_message_is_dropped(update):
    assert normalize_update(update) is None


# --- the token ---


def test_the_vault_token_wins_over_the_env_fallback(make_account, owner, workspace):
    store_vault_token(owner, workspace)
    assert bot_token(make_account()) == TOKEN


def test_the_env_token_is_the_fallback(make_account):
    assert bot_token(make_account()) == ENV_TOKEN


def test_no_token_at_all_is_a_closed_code(make_account, settings):
    settings.TELEGRAM_BOT_TOKEN = ""
    with pytest.raises(TelegramError) as caught:
        bot_token(make_account())
    assert caught.value.code == "credential_missing"


# --- polling ---


def test_a_poll_deletes_the_webhook_once_then_long_polls_from_the_cursor(make_account):
    account = make_account()
    api = FakeBotApi()
    adapter = adapter_for(api)
    adapter.poll_once(account)
    adapter.poll_once(account)

    assert api.methods() == ["deleteWebhook", "getUpdates", "getUpdates"]
    _, _, payload = api.calls[1]
    assert payload["timeout"] == POLL_TIMEOUT_SECONDS == 25
    assert payload["allowed_updates"] == ["message"]
    assert "offset" not in payload
    assert {token for token, _, _ in api.calls} == {ENV_TOKEN}


def test_each_update_is_stored_and_the_cursor_moves_past_it(
    make_account, owner, adapters, llm, django_capture_on_commit_callbacks
):
    account = make_account()
    pair(account, owner, external_id="42")
    api = FakeBotApi(updates=[private(8, text="second"), private(7, text="first")])
    with django_capture_on_commit_callbacks(execute=True):
        consumed = adapter_for(api).poll_once(account)

    assert consumed == 2
    account.refresh_from_db()
    assert account.state[STATE_OFFSET_KEY] == 9
    rows = list(InboundMessage.objects.order_by("message_id"))
    assert [r.message_id for r in rows] == ["7", "8"]
    assert {r.outcome for r in rows} == {InboundMessage.Outcome.ANSWERED}
    # The next poll asks from the stored cursor.
    adapter = adapter_for(api)
    adapter.poll_once(account)
    assert api.calls[-1][2]["offset"] == 9


def test_a_group_update_moves_the_cursor_but_stores_nothing(make_account):
    account = make_account()
    api = FakeBotApi(updates=[private(3, chat_type="group")])
    adapter_for(api).poll_once(account)

    account.refresh_from_db()
    assert account.state[STATE_OFFSET_KEY] == 4
    assert not InboundMessage.objects.exists()


def test_a_redelivered_update_is_deduplicated(make_account, owner, adapters, llm):
    """A crash after the store but before the cursor moved redelivers the
    update; the InboundMessage row drops it."""
    account = make_account()
    pair(account, owner, external_id="42")
    adapter_for(FakeBotApi(updates=[private(3)])).poll_once(account)
    account.state = {}
    account.save(update_fields=["state"])
    adapter_for(FakeBotApi(updates=[private(3)])).poll_once(account)
    assert InboundMessage.objects.count() == 1


def test_the_cursor_does_not_move_when_the_store_fails(make_account, monkeypatch):
    account = make_account()

    def boom(account, envelope):
        raise RuntimeError("db down")

    monkeypatch.setattr("channels.ingest.accept_envelope", boom)
    with pytest.raises(RuntimeError):
        adapter_for(FakeBotApi(updates=[private(3)])).poll_once(account)
    account.refresh_from_db()
    assert STATE_OFFSET_KEY not in account.state


@pytest.mark.parametrize(
    ("api", "code"),
    [
        (FakeBotApi(status=401), "auth_failed"),
        (FakeBotApi(status=404), "auth_failed"),
        (FakeBotApi(status=409), "conflict"),
        (FakeBotApi(status=429), "rate_limited"),
        (FakeBotApi(status=500), "refused"),
        (FakeBotApi(body={"ok": False, "error_code": 409, "description": "x"}), "conflict"),
        (FakeBotApi(error=httpx.ReadTimeout("t")), "timeout"),
        (FakeBotApi(error=httpx.ConnectError("c")), "network"),
    ],
)
def test_failures_are_closed_codes_without_the_token(make_account, api, code):
    with pytest.raises(TelegramError) as caught:
        adapter_for(api).poll_once(make_account())
    assert caught.value.code == code
    assert ENV_TOKEN not in repr(caught.value)
    # No chained httpx error (whose text holds the URL, and so the token).
    error = caught.value
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__


def test_a_body_with_ok_false_maps_its_error_code():
    api = FakeBotApi(body={"ok": False, "error_code": 401})
    api.status = 200
    adapter = adapter_for(api)
    with pytest.raises(TelegramError) as caught:
        adapter._call("t", "getMe", {})
    assert caught.value.code == "auth_failed"


# --- sending ---


def test_a_reply_under_the_limit_is_one_send_message(make_account):
    api = FakeBotApi()
    adapter_for(api).send(make_account(), "42", "hello")
    assert api.calls == [(ENV_TOKEN, "sendMessage", {"chat_id": "42", "text": "hello"})]


def test_a_long_reply_is_chunked_to_the_same_chat(make_account):
    api = FakeBotApi()
    adapter_for(api).send(make_account(), "42", "x" * (TELEGRAM_MESSAGE_LIMIT + 10))
    texts = [payload["text"] for _, _, payload in api.calls]
    assert [len(t) for t in texts] == [TELEGRAM_MESSAGE_LIMIT, 10]
    assert {payload["chat_id"] for _, _, payload in api.calls} == {"42"}


def test_an_empty_reply_is_never_sent_empty(make_account):
    api = FakeBotApi()
    adapter_for(api).send(make_account(), "42", "")
    assert api.calls[0][2]["text"]


def test_a_failed_send_is_a_send_failed_code(make_account):
    with pytest.raises(SendFailed) as caught:
        adapter_for(FakeBotApi(status=401)).send(make_account(), "42", "hi")
    assert caught.value.code == "auth_failed"


def test_the_pipeline_sends_through_the_registered_adapter(
    make_account, owner, llm, django_capture_on_commit_callbacks
):
    """No FakeAdapter here: the real, startup-registered Telegram adapter
    replies over the (mocked) Bot API."""
    from channels.adapters import get_adapter

    account = make_account()
    pair(account, owner, external_id="42")
    api = FakeBotApi(updates=[private(11, text="hi there")])
    adapter = get_adapter("telegram")
    saved = adapter._transport
    adapter._transport = httpx.MockTransport(api)
    try:
        with django_capture_on_commit_callbacks(execute=True):
            adapter.poll_once(account)
    finally:
        adapter._transport = saved
    sends = [payload for _, method, payload in api.calls if method == "sendMessage"]
    assert len(sends) == 1 and sends[0]["chat_id"] == "42" and sends[0]["text"]
    assert AuditLog.objects.filter(action="channel.reply", metadata__outcome="sent").exists()
    assert ChannelPeer.objects.get().external_id == "42"


def test_no_token_reaches_a_log_line_or_an_audit_row(make_account, owner, workspace, caplog):
    store_vault_token(owner, workspace)
    caplog.set_level(logging.DEBUG)
    account = make_account()
    for api in (FakeBotApi(updates=[private(1)]), FakeBotApi(status=401)):
        try:
            adapter_for(api).poll_once(account)
        except TelegramError:
            pass
    assert TOKEN not in caplog.text
    assert TOKEN not in json.dumps([a.metadata for a in AuditLog.objects.all()])


# --- reviewer minors (Phase 16 branch 2) ---


def test_a_conflict_makes_the_next_poll_delete_the_webhook_again(make_account):
    account = make_account()
    api = FakeBotApi()
    adapter = adapter_for(api)
    adapter.poll_once(account)
    api.status = 409
    with pytest.raises(TelegramError):
        adapter.poll_once(account)
    api.status = 200
    adapter.poll_once(account)
    assert api.methods() == [
        "deleteWebhook",
        "getUpdates",
        "getUpdates",
        "deleteWebhook",
        "getUpdates",
    ]


def test_an_empty_vault_value_falls_back_to_the_env_token(make_account, monkeypatch):
    monkeypatch.setattr("connectors.credentials.credential_value", lambda *args: ("bearer", ""))
    assert bot_token(make_account()) == ENV_TOKEN


def test_an_empty_vault_value_without_env_is_missing(make_account, monkeypatch, settings):
    settings.TELEGRAM_BOT_TOKEN = ""
    monkeypatch.setattr("connectors.credentials.credential_value", lambda *args: ("bearer", ""))
    with pytest.raises(TelegramError) as caught:
        bot_token(make_account())
    assert caught.value.code == "credential_missing"


def test_an_adapter_built_without_a_transport_never_reaches_the_network(make_account):
    """Not only the registered instance: any TelegramAdapter() under the
    test settings gets a refusing transport."""
    with pytest.raises(TelegramError) as caught:
        TelegramAdapter().poll_once(make_account())
    assert caught.value.code == "refused"

"""The Slack adapter (Phase 16 D4): Socket Mode over `apps.connections.open`
with the app token, every envelope acked by its id only after the message
is stored, IM messages only (no subtype, no bot), `team:user` ids,
reconnect on `disconnect`, ping and idle timeout, replies through
conversations.open + chat.postMessage chunked at 3500, tokens from the
vault and never in an error, a log line or audit. Fakes only; no network."""

import json
import logging

import httpx
import pytest
from cryptography.fernet import Fernet

from audit.models import AuditLog
from channels.adapters import SendFailed
from channels.adapters.slack import (
    IDLE_TIMEOUT_SECONDS,
    PING_INTERVAL_SECONDS,
    SLACK_MESSAGE_LIMIT,
    SlackAdapter,
    SlackError,
    chunks,
    normalize_event,
)
from channels.adapters.wsclient import WsClosed
from channels.models import InboundMessage
from channels.tests.fakes import IDLE, STOP, Clock, Dialer, FakeSession, FakeWs
from connectors.credentials import create_credential
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db

APP_TOKEN = "xapp-1-APP-TOKEN-CANARY"
BOT_TOKEN = "xoxb-BOT-TOKEN-CANARY"
SOCKET_URL = "wss://wss-primary.slack.com/link/?ticket=TICKET-CANARY&app_id=A1"


@pytest.fixture(autouse=True)
def vault_key(settings):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()


def store(owner, workspace, name, value):
    create_credential(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        connector="channel_slack",
        name=name,
        kind="bearer",
        value=value,
    )


@pytest.fixture
def account(make_account, owner, workspace):
    store(owner, workspace, "app_token", APP_TOKEN)
    store(owner, workspace, "bot_token", BOT_TOKEN)
    return make_account(kind="slack")


def im_event(ts="1700000000.000100", user="U42", text="hello", **extra):
    event = {
        "type": "message",
        "channel_type": "im",
        "channel": "D99",
        "user": user,
        "text": text,
        "ts": ts,
    }
    event.update(extra)
    return {"team_id": "T1", "event": event, "event_id": "Ev1"}


def envelope(envelope_id, payload, kind="events_api"):
    return {"envelope_id": envelope_id, "type": kind, "payload": payload}


class FakeWebApi:
    def __init__(self, open_body=None, status=200, post_body=None):
        self.calls = []
        self.open_body = open_body or {"ok": True, "url": SOCKET_URL}
        self.status = status
        self.post_body = post_body

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        self.calls.append(
            (method, request.headers.get("authorization"), json.loads(request.content))
        )
        if self.status != 200:
            return httpx.Response(self.status)
        if method == "apps.connections.open":
            return httpx.Response(200, json=self.open_body)
        if method == "conversations.open":
            return httpx.Response(200, json={"ok": True, "channel": {"id": "D99"}})
        return httpx.Response(200, json=self.post_body or {"ok": True, "ts": "1.2"})


class Rig:
    def __init__(self, *scripts, api=None, on_send=None):
        self.clock = Clock()
        self.session = FakeSession()
        self.api = api or FakeWebApi()
        self.conns = [
            FakeWs(s, clock=self.clock, session=self.session, on_send=on_send) for s in scripts
        ]
        self.dialer = Dialer(*self.conns)
        self.adapter = SlackAdapter(
            transport=httpx.MockTransport(self.api), ws_connect=self.dialer, monotonic=self.clock
        )

    def run(self, account):
        self.session.stop = FakeSession._Flag()
        return self.adapter.run_session(account, self.session)


# --- normalisation ---


def test_an_im_message_becomes_an_envelope():
    env = normalize_event(im_event())
    assert env.external_id == "T1:U42"
    assert env.message_id == "D99:1700000000.000100"
    assert env.text == "hello" and env.is_direct


@pytest.mark.parametrize(
    "payload",
    [
        im_event(channel_type="channel"),
        im_event(channel_type="group"),
        im_event(channel_type="mpim"),
        im_event(subtype="message_changed"),
        im_event(subtype="bot_message"),
        im_event(bot_id="B1"),
        im_event(text=""),
        {**im_event(), "event": {**im_event()["event"], "type": "app_mention"}},
        {**im_event(), "team_id": None},
        "nope",
    ],
)
def test_everything_but_a_persons_im_text_is_dropped(payload):
    assert normalize_event(payload) is None


def test_chunks_cut_at_3500():
    assert [len(c) for c in chunks("z" * 8000)] == [3500, 3500, 1000]
    assert SLACK_MESSAGE_LIMIT == 3500 and chunks("") == ["(empty reply)"]


# --- the Socket Mode session ---


def test_the_app_token_opens_the_socket_and_each_envelope_is_acked_after_storing(account):
    acks_with_row = []

    def on_send(frame):
        acks_with_row.append(
            (frame["envelope_id"], InboundMessage.objects.filter(external_id="T1:U42").count())
        )

    rig = Rig(
        [
            {"type": "hello", "num_connections": 1},
            envelope("e1", im_event(text="hi friday")),
            envelope("e2", im_event(ts="2.0", channel_type="channel")),
            envelope("e3", im_event(ts="3.0", bot_id="B9")),
            envelope("e4", {"command": "/x"}, kind="slash_commands"),
            STOP,
        ],
        on_send=on_send,
    )
    assert rig.run(account) == "stopped"
    assert rig.api.calls[0][:2] == ("apps.connections.open", f"Bearer {APP_TOKEN}")
    assert rig.dialer.urls == [SOCKET_URL]
    # Every envelope acked, the stored one only once its row existed.
    assert acks_with_row == [("e1", 1), ("e2", 1), ("e3", 1), ("e4", 1)]
    rows = list(InboundMessage.objects.all())
    assert [(r.external_id, r.message_id, r.text) for r in rows] == [
        ("T1:U42", "D99:1700000000.000100", "hi friday")
    ]
    assert rig.session.oks >= 1


def test_a_storing_failure_leaves_the_envelope_unacked(account, monkeypatch):
    from channels import ingest

    def boom(account, envelope):
        raise RuntimeError("database down")

    monkeypatch.setattr(ingest, "accept_envelope", boom)
    rig = Rig([{"type": "hello"}, envelope("e1", im_event())])
    with pytest.raises(RuntimeError):
        rig.run(account)
    assert rig.conns[0].sent == []


def test_a_redelivered_envelope_is_stored_once_and_acked_again(account):
    rig = Rig([envelope("e1", im_event()), envelope("e1", im_event()), STOP])
    rig.run(account)
    assert InboundMessage.objects.count() == 1
    assert [f["envelope_id"] for f in rig.conns[0].sent] == ["e1", "e1"]


def test_disconnect_asks_for_a_reconnect_with_a_fresh_url(account):
    rig = Rig([{"type": "hello"}, {"type": "disconnect", "reason": "refresh_requested"}], [STOP])
    assert rig.run(account) == "reconnect"
    assert rig.run(account) == "stopped"
    assert [c[0] for c in rig.api.calls] == ["apps.connections.open"] * 2


def test_pings_and_the_idle_timeout(account):
    rig = Rig([IDLE] * 200)
    with pytest.raises(SlackError) as caught:
        rig.run(account)
    assert caught.value.code == "timeout"
    assert rig.conns[0].pings == int(IDLE_TIMEOUT_SECONDS // PING_INTERVAL_SECONDS)


def test_a_dropped_socket_is_a_closed_code(account):
    rig = Rig([{"type": "hello"}, WsClosed("network")])
    with pytest.raises(SlackError) as caught:
        rig.run(account)
    assert caught.value.code == "network"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"ok": False, "error": "invalid_auth"}, "auth_failed"),
        ({"ok": False, "error": "ratelimited"}, "rate_limited"),
        ({"ok": False, "error": "something CANARY"}, "refused"),
        ({"ok": True, "url": "wss://evil.example/socket"}, "bad_response"),
        ({"ok": True, "url": "ws://wss-primary.slack.com/x"}, "bad_response"),
        ({"ok": True}, "bad_response"),
    ],
)
def test_open_failures_are_closed_codes_and_dial_nothing(account, body, code):
    rig = Rig([STOP], api=FakeWebApi(open_body=body))
    with pytest.raises(SlackError) as caught:
        rig.run(account)
    assert caught.value.code == code
    assert "CANARY" not in str(caught.value)
    assert rig.dialer.urls == []


def test_a_missing_app_token_is_a_closed_code(make_account):
    rig = Rig([STOP])
    with pytest.raises(SlackError) as caught:
        rig.run(make_account(kind="slack"))
    assert caught.value.code == "credential_missing"
    assert rig.api.calls == []


def test_an_unconfigured_adapter_cannot_reach_the_network_under_test_settings(account):
    with pytest.raises(SlackError) as caught:
        SlackAdapter().run_session(account, FakeSession())
    assert caught.value.code == "refused"
    with pytest.raises(SendFailed):
        SlackAdapter().send(account, "T1:U42", "hi")


# --- replies ---


def test_a_reply_opens_the_im_once_and_posts_chunks_with_the_bot_token(account):
    api = FakeWebApi()
    adapter = SlackAdapter(transport=httpx.MockTransport(api))
    adapter.send(account, "T1:U42", "q" * 4000)
    adapter.send(account, "T1:U42", "again")
    assert [c[0] for c in api.calls] == [
        "conversations.open",
        "chat.postMessage",
        "chat.postMessage",
        "chat.postMessage",
    ]
    assert api.calls[0][2] == {"users": "U42"}
    assert [len(c[2]["text"]) for c in api.calls[1:3]] == [3500, 500]
    assert {c[2]["channel"] for c in api.calls[1:]} == {"D99"}
    assert {c[1] for c in api.calls} == {f"Bearer {BOT_TOKEN}"}


def test_a_failed_reply_is_a_closed_code(account, caplog):
    api = FakeWebApi(post_body={"ok": False, "error": "token_revoked"})
    with caplog.at_level(logging.DEBUG), pytest.raises(SendFailed) as caught:
        SlackAdapter(transport=httpx.MockTransport(api)).send(account, "T1:U42", "hi")
    assert caught.value.code == "auth_failed"
    assert BOT_TOKEN not in caplog.text


def test_a_malformed_peer_id_is_refused(account):
    with pytest.raises(SendFailed) as caught:
        SlackAdapter(transport=httpx.MockTransport(FakeWebApi())).send(account, "U42", "hi")
    assert caught.value.code == "refused"


def test_no_token_ticket_or_text_in_logs_or_audit(account, caplog):
    rig = Rig([envelope("e1", im_event(text="TEXT-CANARY")), WsClosed("network")])
    with caplog.at_level(logging.DEBUG), pytest.raises(SlackError) as caught:
        rig.run(account)
    blobs = [
        str(caught.value),
        caplog.text,
        json.dumps([a.metadata for a in AuditLog.objects.all()]),
    ]
    for blob in blobs:
        for secret in (APP_TOKEN, BOT_TOKEN, "TICKET-CANARY", "TEXT-CANARY"):
            assert secret not in blob


# --- review fixes: 429 retry, stale IM channel, socket URL shape ---


class ScriptedWebApi:
    """`chat.postMessage` answers the scripted results in turn (an HTTP
    status, or a Slack error string), then ok; conversations.open always
    succeeds with a fresh IM id."""

    def __init__(self, *results, retry_after="2"):
        self.results = list(results)
        self.retry_after = retry_after
        self.calls = []
        self.opened = 0

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        self.calls.append((method, json.loads(request.content)))
        if method == "conversations.open":
            self.opened += 1
            return httpx.Response(200, json={"ok": True, "channel": {"id": f"D{self.opened}"}})
        result = self.results.pop(0) if self.results else None
        if result == 429:
            return httpx.Response(429, headers={"Retry-After": self.retry_after})
        if isinstance(result, str):
            return httpx.Response(200, json={"ok": False, "error": result})
        return httpx.Response(200, json={"ok": True})


def test_a_rate_limited_reply_waits_once_and_retries(account):
    api = ScriptedWebApi(429)
    slept = []
    SlackAdapter(transport=httpx.MockTransport(api), sleep=slept.append).send(
        account, "T1:U42", "hi"
    )
    assert slept == [2.0]
    assert [m for m, _ in api.calls].count("chat.postMessage") == 2


def test_a_second_429_is_rate_limited_and_the_wait_is_capped(account):
    api = ScriptedWebApi(429, 429, retry_after="90")
    slept = []
    with pytest.raises(SendFailed) as caught:
        SlackAdapter(transport=httpx.MockTransport(api), sleep=slept.append).send(
            account, "T1:U42", "hi"
        )
    assert caught.value.code == "rate_limited"
    assert slept == [5.0]


def test_a_refused_post_forgets_the_im_channel(account):
    api = ScriptedWebApi("channel_not_found")
    adapter = SlackAdapter(transport=httpx.MockTransport(api), sleep=lambda s: None)
    with pytest.raises(SendFailed) as caught:
        adapter.send(account, "T1:U42", "hi")
    assert caught.value.code == "refused"
    adapter.send(account, "T1:U42", "again")
    assert api.opened == 2
    assert api.calls[-1] == ("chat.postMessage", {"channel": "D2", "text": "again"})


@pytest.mark.parametrize(
    "url",
    [
        "wss://wss-primary.slack.com:8443/link/?ticket=x",
        "wss://user:pw@wss-primary.slack.com/link/",
        "wss://evil.example@wss-primary.slack.com/link/",
        "wss://wss-primary.slack.com:bad/link/",
    ],
)
def test_a_socket_url_with_a_port_or_userinfo_is_refused(account, url):
    rig = Rig([STOP], api=FakeWebApi(open_body={"ok": True, "url": url}))
    with pytest.raises(SlackError) as caught:
        rig.run(account)
    assert caught.value.code == "bad_response"
    assert rig.dialer.urls == []


def test_the_standard_socket_url_is_accepted(account):
    url = "wss://wss-primary.slack.com:443/link/?ticket=x"
    rig = Rig([STOP], api=FakeWebApi(open_body={"ok": True, "url": url}))
    assert rig.run(account) == "stopped"
    assert rig.dialer.urls == [url]

"""The Discord adapter (Phase 16 D4): gateway identify with DM intents only,
heartbeat and zombie detection, resume, DM-only envelopes, the resume
sequence advanced only after the message is stored, REST replies chunked at
2000, the token from the vault only and never in an error, a log line or
audit. Fake websocket connections and an `httpx.MockTransport`; no network."""

import json
import logging

import httpx
import pytest
from cryptography.fernet import Fernet

from audit.models import AuditLog
from channels.adapters import SendFailed
from channels.adapters.discord import (
    DISCORD_MESSAGE_LIMIT,
    GATEWAY_URL,
    INTENTS,
    DiscordAdapter,
    DiscordError,
    chunks,
    normalize_message,
)
from channels.adapters.wsclient import WsClosed
from channels.models import InboundMessage
from channels.tests.fakes import IDLE, STOP, Clock, Dialer, FakeSession, FakeWs
from connectors.credentials import create_credential
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db

TOKEN = "MTIz.DISCORD-TOKEN-CANARY.xyz"
BOT_ID = "900"
RESUME_URL = "wss://gateway-us-east1-b.discord.gg"


@pytest.fixture(autouse=True)
def vault_key(settings):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()


@pytest.fixture
def account(make_account, owner, workspace):
    create_credential(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        connector="channel_discord",
        name="bot_token",
        kind="bearer",
        value=TOKEN,
    )
    return make_account(kind="discord")


def dm(message_id="1001", author="42", text="hello", **extra):
    data = {
        "id": message_id,
        "channel_id": "777",
        "type": 0,
        "content": text,
        "author": {"id": author, "username": "ada", "global_name": "Ada"},
    }
    data.update(extra)
    return data


def hello(interval_ms=45000):
    return {"op": 10, "d": {"heartbeat_interval": interval_ms}}


def ready(seq=1):
    return {
        "op": 0,
        "s": seq,
        "t": "READY",
        "d": {"session_id": "sess-1", "resume_gateway_url": RESUME_URL, "user": {"id": BOT_ID}},
    }


def dispatch(seq, data, kind="MESSAGE_CREATE"):
    return {"op": 0, "s": seq, "t": kind, "d": data}


class Rig:
    def __init__(self, *scripts, transport=None):
        self.clock = Clock()
        self.session = FakeSession()
        self.conns = [FakeWs(s, clock=self.clock, session=self.session) for s in scripts]
        self.dialer = Dialer(*self.conns)
        self.adapter = DiscordAdapter(
            transport=transport, ws_connect=self.dialer, monotonic=self.clock, rng=lambda: 1.0
        )

    def run(self, account):
        self.session.stop = FakeSession._Flag()
        return self.adapter.run_session(account, self.session)


# --- normalisation ---


def test_a_dm_becomes_an_envelope():
    envelope = normalize_message(dm(), BOT_ID)
    assert (envelope.external_id, envelope.message_id, envelope.text) == ("42", "1001", "hello")
    assert envelope.is_direct and envelope.display == "Ada"


@pytest.mark.parametrize(
    "data",
    [
        dm(guild_id="555"),
        dm(author="900"),  # the bot itself
        dm(webhook_id="1"),
        dm(type=7),  # a system message (member join)
        dm(text="  "),
        dm(message_id="abc"),
        {**dm(), "author": {"id": "42", "bot": True}},
        {**dm(), "author": {"id": "42", "system": True}},
        {**dm(), "author": {"id": 42}},
        "not-a-dict",
    ],
)
def test_guild_bot_and_system_messages_are_dropped(data):
    assert normalize_message(data, BOT_ID) is None


def test_chunks_cut_at_2000_and_never_send_an_empty_message():
    assert [len(c) for c in chunks("x" * 4500)] == [2000, 2000, 500]
    assert DISCORD_MESSAGE_LIMIT == 2000
    assert chunks("") == ["(empty reply)"]


# --- the gateway session ---


def test_identify_with_dm_intents_and_store_only_dms(account):
    rig = Rig(
        [
            hello(),
            ready(1),
            dispatch(2, dm("1001", text="hi friday")),
            dispatch(3, dm("1002", guild_id="555")),
            dispatch(4, {**dm("1003"), "author": {"id": "7", "bot": True}}),
            dispatch(5, dm("1004", author=BOT_ID)),
            STOP,
        ]
    )
    assert rig.run(account) == "stopped"
    identify = rig.conns[0].sent[0]
    assert identify["op"] == 2
    assert identify["d"]["intents"] == INTENTS == (1 << 12) | (1 << 15)
    assert identify["d"]["token"] == TOKEN
    assert rig.dialer.urls == [GATEWAY_URL]
    rows = list(InboundMessage.objects.all())
    assert [(r.message_id, r.external_id, r.text) for r in rows] == [("1001", "42", "hi friday")]
    assert rig.session.oks >= 1  # READY
    assert rig.conns[0].closed_with == 1000


def test_heartbeats_follow_the_hello_interval_and_a_missing_ack_is_a_zombie(account):
    rig = Rig([hello(1000), ready(1), IDLE, {"op": 11}, IDLE, IDLE, IDLE])
    with pytest.raises(DiscordError) as caught:
        rig.run(account)
    assert caught.value.code == "heartbeat_timeout"
    beats = [frame for frame in rig.conns[0].sent if frame["op"] == 1]
    assert [b["d"] for b in beats] == [1, 1]
    assert rig.session.oks >= 2  # READY + the ACK


def test_a_server_heartbeat_request_is_answered_at_once(account):
    rig = Rig([hello(), ready(3), {"op": 1}, STOP])
    rig.run(account)
    assert {"op": 1, "d": 3} in rig.conns[0].sent


def test_reconnect_resumes_on_the_resume_url_with_the_last_sequence(account):
    rig = Rig(
        [hello(), ready(1), dispatch(2, dm("1001")), {"op": 7}],
        [hello(), dispatch(3, {}, kind="RESUMED"), STOP],
    )
    assert rig.run(account) == "reconnect"
    assert rig.run(account) == "stopped"
    assert rig.dialer.urls == [GATEWAY_URL, RESUME_URL + "/?v=10&encoding=json"]
    resume = rig.conns[1].sent[0]
    assert resume == {"op": 6, "d": {"token": TOKEN, "session_id": "sess-1", "seq": 2}}


def test_a_resume_url_off_the_gateway_domain_is_not_followed(account):
    evil = {**ready(1), "d": {**ready(1)["d"], "resume_gateway_url": "wss://evil.example"}}
    rig = Rig([hello(), evil, {"op": 7}], [hello(), STOP])
    rig.run(account)
    rig.run(account)
    assert rig.dialer.urls == [GATEWAY_URL, GATEWAY_URL]
    # The resume itself still goes out, on the fixed gateway host.
    assert rig.conns[1].sent[0]["op"] == 6


def test_an_unresumable_invalid_session_identifies_afresh(account):
    rig = Rig([hello(), ready(1), {"op": 9, "d": False}], [hello(), STOP])
    with pytest.raises(DiscordError) as caught:
        rig.run(account)
    assert caught.value.code == "invalid_session"
    rig.run(account)
    assert rig.conns[1].sent[0]["op"] == 2


@pytest.mark.parametrize(
    ("close_code", "code"),
    [(4004, "auth_failed"), (4014, "intents_disallowed"), (4009, "session_expired")],
)
def test_gateway_close_codes_are_closed_codes_and_drop_the_session(account, close_code, code):
    rig = Rig([hello(), ready(1), WsClosed("closed", close_code)], [hello(), STOP])
    with pytest.raises(DiscordError) as caught:
        rig.run(account)
    assert caught.value.code == code
    rig.run(account)
    assert rig.conns[1].sent[0]["op"] == 2  # identify, not resume


def test_a_dropped_connection_keeps_the_session_for_a_resume(account):
    rig = Rig([hello(), ready(4), WsClosed("network")], [hello(), STOP])
    with pytest.raises(DiscordError) as caught:
        rig.run(account)
    assert caught.value.code == "network"
    rig.run(account)
    assert rig.conns[1].sent[0]["op"] == 6


def test_the_sequence_moves_only_after_the_message_is_stored(account, monkeypatch):
    """A crash while storing leaves the resume sequence before the message,
    so the resume replays it (and the dedupe row would drop a copy)."""
    from channels import ingest

    def boom(account, envelope):
        raise RuntimeError("database down")

    rig = Rig([hello(), ready(1), dispatch(2, dm("1001"))], [hello(), STOP])
    monkeypatch.setattr(ingest, "accept_envelope", boom)
    with pytest.raises(RuntimeError):
        rig.run(account)
    monkeypatch.undo()
    rig.run(account)
    assert rig.conns[1].sent[0]["d"]["seq"] == 1


def test_a_redelivered_message_is_stored_once(account):
    rig = Rig([hello(), ready(1), dispatch(2, dm("1001")), dispatch(3, dm("1001")), STOP])
    rig.run(account)
    assert InboundMessage.objects.filter(message_id="1001").count() == 1


def test_no_hello_is_a_timeout(account):
    rig = Rig([IDLE] * 40)
    with pytest.raises(DiscordError) as caught:
        rig.run(account)
    assert caught.value.code == "timeout"


def test_a_missing_token_is_a_closed_code_and_dials_nothing(make_account):
    rig = Rig([hello()])
    with pytest.raises(DiscordError) as caught:
        rig.run(make_account(kind="discord"))
    assert caught.value.code == "credential_missing"
    assert rig.dialer.urls == []


def test_an_unconfigured_adapter_cannot_reach_the_network_under_test_settings(account):
    with pytest.raises(DiscordError) as caught:
        DiscordAdapter().run_session(account, FakeSession())
    assert caught.value.code == "refused"
    with pytest.raises(SendFailed) as sent:
        DiscordAdapter().send(account, "42", "hi")
    assert sent.value.code == "refused"


# --- replies ---


class FakeRest:
    def __init__(self, status=200):
        self.calls = []
        self.status = status

    def __call__(self, request):
        self.calls.append(
            (request.url.path, request.headers.get("authorization"), json.loads(request.content))
        )
        if self.status != 200:
            return httpx.Response(self.status, json={"message": "provider text CANARY"})
        if request.url.path.endswith("/users/@me/channels"):
            return httpx.Response(200, json={"id": "777", "type": 1})
        return httpx.Response(200, json={"id": "1"})


def test_a_reply_opens_the_dm_once_and_is_chunked_without_mentions(account):
    api = FakeRest()
    adapter = DiscordAdapter(transport=httpx.MockTransport(api))
    adapter.send(account, "42", "y" * 2500)
    adapter.send(account, "42", "@everyone hi")
    paths = [path for path, _, _ in api.calls]
    assert paths == [
        "/api/v10/users/@me/channels",
        "/api/v10/channels/777/messages",
        "/api/v10/channels/777/messages",
        "/api/v10/channels/777/messages",
    ]
    assert api.calls[0][2] == {"recipient_id": "42"}
    assert [len(body["content"]) for _, _, body in api.calls[1:3]] == [2000, 500]
    assert all(body["allowed_mentions"] == {"parse": []} for _, _, body in api.calls[1:])
    assert {auth for _, auth, _ in api.calls} == {f"Bot {TOKEN}"}


@pytest.mark.parametrize(
    ("status", "code"), [(401, "auth_failed"), (403, "refused"), (429, "rate_limited")]
)
def test_a_failed_reply_is_a_closed_code_without_the_token(account, status, code, caplog):
    adapter = DiscordAdapter(transport=httpx.MockTransport(FakeRest(status)))
    with caplog.at_level(logging.DEBUG), pytest.raises(SendFailed) as caught:
        adapter.send(account, "42", "hi")
    assert caught.value.code == code
    assert TOKEN not in repr(caught.value) and "CANARY" not in str(caught.value)
    assert TOKEN not in caplog.text


def test_a_non_numeric_peer_id_is_refused(account):
    with pytest.raises(SendFailed) as caught:
        DiscordAdapter(transport=httpx.MockTransport(FakeRest())).send(account, "../x", "hi")
    assert caught.value.code == "refused"


def test_no_secret_or_text_in_logs_or_audit(account, caplog):
    rig = Rig([hello(), ready(1), dispatch(2, dm("1001", text="TEXT-CANARY")), WsClosed("network")])
    with caplog.at_level(logging.DEBUG), pytest.raises(DiscordError) as caught:
        rig.run(account)
    assert TOKEN not in str(caught.value)
    for blob in [caplog.text, *(json.dumps(a.metadata) for a in AuditLog.objects.all())]:
        assert TOKEN not in blob and "TEXT-CANARY" not in blob


# --- review fixes: 429 retry, stale DM channel ---


class ScriptedRest:
    """Answers message posts with the scripted statuses in turn (then 200);
    the DM-channel lookup always succeeds with a fresh id."""

    def __init__(self, *statuses, retry_after="0.5"):
        self.statuses = list(statuses)
        self.retry_after = retry_after
        self.paths = []
        self.opened = 0

    def __call__(self, request):
        self.paths.append(request.url.path)
        if request.url.path.endswith("/users/@me/channels"):
            self.opened += 1
            return httpx.Response(200, json={"id": str(700 + self.opened)})
        status = self.statuses.pop(0) if self.statuses else 200
        if status == 429:
            return httpx.Response(429, headers={"Retry-After": self.retry_after}, json={})
        return httpx.Response(status, json={"id": "1"})


def test_a_rate_limited_reply_waits_once_and_retries(account):
    api = ScriptedRest(429)
    slept = []
    DiscordAdapter(transport=httpx.MockTransport(api), sleep=slept.append).send(account, "42", "hi")
    assert slept == [0.5]
    assert api.paths.count("/api/v10/channels/701/messages") == 2


def test_a_second_429_is_rate_limited_and_the_wait_is_capped(account):
    api = ScriptedRest(429, 429, retry_after="600")
    slept = []
    with pytest.raises(SendFailed) as caught:
        DiscordAdapter(transport=httpx.MockTransport(api), sleep=slept.append).send(
            account, "42", "hi"
        )
    assert caught.value.code == "rate_limited"
    assert slept == [5.0]


def test_a_refused_post_forgets_the_dm_channel(account):
    api = ScriptedRest(403)
    adapter = DiscordAdapter(transport=httpx.MockTransport(api), sleep=lambda s: None)
    with pytest.raises(SendFailed):
        adapter.send(account, "42", "hi")
    adapter.send(account, "42", "again")
    assert api.opened == 2
    assert api.paths[-1] == "/api/v10/channels/702/messages"

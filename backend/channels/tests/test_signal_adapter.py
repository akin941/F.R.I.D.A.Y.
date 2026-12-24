"""The Signal adapter (Phase 16 D5): JSON-RPC to a local signal-cli daemon
(`receive` in manual mode, `send` to the peer's UUID), the daemon host
restricted to loopback / the compose service, direct text messages only,
the sender's UUID as the immutable id and never a phone number anywhere.
The daemon is a fake behind `httpx.MockTransport`; no network."""

import json
import logging

import httpx
import pytest

from audit.models import AuditLog
from channels.adapters import SendFailed, get_adapter
from channels.adapters.signal import (
    RECEIVE_MAX_MESSAGES,
    RECEIVE_TIMEOUT_SECONDS,
    SIGNAL_MESSAGE_LIMIT,
    SignalAdapter,
    SignalError,
    config_problem,
    daemon_endpoint,
    normalize_envelope,
)
from channels.models import ChannelAccount, ChannelPeer, InboundMessage, PairingRequest
from channels.runner import Runner
from channels.tests.helpers import pair

pytestmark = pytest.mark.django_db

OWN_NUMBER = "+491701234567"
SENDER_NUMBER = "+905321112233"
SENDER_UUID = "a1b2c3d4-e5f6-4789-8abc-0123456789ab"
OTHER_UUID = "0f0e0d0c-0b0a-4998-8776-655443322110"


def item(
    text="hello",
    *,
    ts=1733400000000,
    uuid=SENDER_UUID,
    number=SENDER_NUMBER,
    name="Ada",
    data_extra=None,
    **env_extra,
):
    """One `receive` result item the way signal-cli shapes it."""
    data = {"timestamp": ts, "message": text, "expiresInSeconds": 0, "viewOnce": False}
    data.update(data_extra or {})
    envelope = {
        "source": number,
        "sourceNumber": number,
        "sourceUuid": uuid,
        "sourceName": name,
        "sourceDevice": 1,
        "timestamp": ts,
        "dataMessage": data,
    }
    envelope.update(env_extra)
    return {"envelope": envelope, "account": OWN_NUMBER}


class FakeDaemon:
    """Records each JSON-RPC call as (url, method, params); `receive`
    answers from `queue` (once), `send` with a timestamp."""

    def __init__(
        self, queue=None, *, status=200, body=None, error=None, rpc_error=None, send_results=None
    ):
        # `send_results`: the `results` list per send call, in turn (the
        # last one repeats); default one SUCCESS for the recipient.
        self.send_results = list(send_results or [])
        self.calls = []
        self.queue = list(queue or [])
        self.status = status
        self.body = body
        self.error = error
        self.rpc_error = rpc_error

    def __call__(self, request):
        payload = json.loads(request.content)
        assert payload["jsonrpc"] == "2.0"
        self.calls.append((str(request.url), payload["method"], payload["params"]))
        if self.error is not None:
            raise self.error
        if self.status != 200:
            return httpx.Response(self.status, text="daemon says " + SENDER_NUMBER)
        if self.body is not None:
            return httpx.Response(200, content=self.body)
        if self.rpc_error is not None:
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "error": {"code": self.rpc_error, "message": "for " + SENDER_NUMBER},
                },
            )
        if payload["method"] == "receive":
            result, self.queue = self.queue, []
        else:
            results = [
                {
                    "recipientAddress": {"uuid": SENDER_UUID, "number": SENDER_NUMBER},
                    "type": "SUCCESS",
                }
            ]
            if self.send_results:
                many = len(self.send_results) > 1
                results = self.send_results.pop(0) if many else self.send_results[0]
            result = {"timestamp": 1, "results": results}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})

    def methods(self):
        return [method for _, method, _ in self.calls]


def adapter_for(daemon):
    return SignalAdapter(transport=httpx.MockTransport(daemon))


@pytest.fixture(autouse=True)
def signal_settings(settings):
    settings.SIGNAL_CLI_URL = "http://signal-cli:8080"
    settings.SIGNAL_ACCOUNT = OWN_NUMBER
    return settings


def signal_account(make_account, **fields):
    return make_account("signal", **fields)


# --- normalisation ---


def test_a_direct_text_message_becomes_an_envelope_keyed_on_the_uuid():
    envelope = normalize_envelope(item("hi", ts=1733400000123))
    assert envelope.external_id == SENDER_UUID
    assert envelope.message_id == f"{SENDER_UUID}:1733400000123"
    assert envelope.text == "hi"
    assert envelope.is_direct is True
    assert envelope.display == "Ada"
    assert SENDER_NUMBER not in repr(envelope)


def test_the_service_id_stands_in_when_source_uuid_is_absent():
    raw = item()
    del raw["envelope"]["sourceUuid"]
    raw["envelope"]["sourceServiceId"] = SENDER_UUID.upper()
    assert normalize_envelope(raw).external_id == SENDER_UUID


@pytest.mark.parametrize(
    "raw",
    [
        item(data_extra={"groupInfo": {"groupId": "g==", "type": "DELIVER"}}),
        item(data_extra={"groupV2": {"id": "g=="}}),
        item(data_extra={"reaction": {"emoji": "+", "targetSentTimestamp": 1}}),
        item(data_extra={"remoteDelete": {"timestamp": 1}}),
        item(data_extra={"storyContext": {"authorUuid": SENDER_UUID}}),
        item(syncMessage={"sentMessage": {"message": "from my phone"}}),
        item(receiptMessage={"isDelivery": True, "timestamps": [1]}),
        item(typingMessage={"action": "STARTED"}),
        item(callMessage={"offerMessage": {}}),
        item(storyMessage={"textAttachment": {}}),
        item(editMessage={"dataMessage": {"message": "edited"}}),
        item(""),
        item("   "),
        item(uuid=None),  # a number but no UUID: never keyed on the number
        item(uuid=SENDER_NUMBER),
        item(uuid="PNI:" + SENDER_UUID),
        item(uuid="not-a-uuid"),
        item(ts=0),
        item(ts="1733400000000"),
        item(ts=True),
        {"envelope": {"sourceUuid": SENDER_UUID, "timestamp": 1}},  # no dataMessage
        {"envelope": "x"},
        "not-a-dict",
    ],
)
def test_anything_but_a_direct_text_message_with_a_uuid_is_dropped(raw):
    assert normalize_envelope(raw) is None


@pytest.mark.parametrize("name", [SENDER_NUMBER, "+90 532 111 22 33", "0532-111-2233", None])
def test_a_phone_number_is_never_the_display_label(name):
    assert normalize_envelope(item(name=name)).display == ""


# --- the daemon URL (SSRF guard) ---


@pytest.mark.parametrize(
    ("url", "endpoint"),
    [
        ("http://signal-cli:8080", "http://signal-cli:8080/api/v1/rpc"),
        ("http://signal-cli", "http://signal-cli:8080/api/v1/rpc"),
        ("http://127.0.0.1:7583/", "http://127.0.0.1:7583/api/v1/rpc"),
        ("http://localhost:8080", "http://localhost:8080/api/v1/rpc"),
        ("http://[::1]:8080", "http://[::1]:8080/api/v1/rpc"),
        ("  HTTP://Signal-CLI:8080  ", "http://signal-cli:8080/api/v1/rpc"),
    ],
)
def test_loopback_and_the_compose_service_are_the_only_daemon_hosts(settings, url, endpoint):
    settings.SIGNAL_CLI_URL = url
    assert daemon_endpoint() == endpoint


@pytest.mark.parametrize(
    "url",
    [
        "https://signal-cli:8080",
        "ftp://127.0.0.1",
        "http://169.254.169.254/",
        "http://10.0.0.5:8080",
        "http://192.168.1.20:8080",
        "http://0.0.0.0:8080",
        "http://example.com:8080",
        "http://signal-cli.evil.example:8080",
        "http://127.0.0.1.nip.io:8080",
        "http://user:pw@signal-cli:8080",
        "http://evil.example@127.0.0.1:8080",
        "http://signal-cli:8080/api/v1/rpc",
        "http://signal-cli:8080/?next=http://evil",
        "http://signal-cli:8080#x",
        "http://signal-cli:99999",
        "http://signal-cli:port",
        "signal-cli:8080",
        "http://host.docker.internal:8080",
    ],
)
def test_any_other_daemon_url_is_refused_before_a_request(make_account, settings, url):
    settings.SIGNAL_CLI_URL = url
    daemon = FakeDaemon([item()])
    adapter = adapter_for(daemon)
    with pytest.raises(SignalError) as caught:
        adapter.poll_once(signal_account(make_account))
    assert caught.value.code == "daemon_url_refused"
    with pytest.raises(SendFailed) as sent:
        adapter.send(None, SENDER_UUID, "hi")
    assert sent.value.code == "daemon_url_refused"
    assert daemon.calls == []
    assert config_problem() == "daemon_url_refused"


def test_no_url_is_not_configured_and_no_account_is_account_missing(make_account, settings):
    account = signal_account(make_account)
    daemon = FakeDaemon()
    settings.SIGNAL_CLI_URL = ""
    with pytest.raises(SignalError) as caught:
        adapter_for(daemon).poll_once(account)
    assert caught.value.code == "not_configured" == config_problem()
    settings.SIGNAL_CLI_URL = "http://signal-cli:8080"
    settings.SIGNAL_ACCOUNT = ""
    with pytest.raises(SignalError) as caught:
        adapter_for(daemon).poll_once(account)
    assert caught.value.code == "account_missing" == config_problem()
    with pytest.raises(SendFailed) as sent:
        adapter_for(daemon).send(account, SENDER_UUID, "hi")
    assert sent.value.code == "account_missing"
    assert daemon.calls == []
    settings.SIGNAL_ACCOUNT = OWN_NUMBER
    assert config_problem() is None


# --- the poll ---


def test_a_poll_receives_with_a_timeout_and_stores_only_direct_text(make_account):
    account = signal_account(make_account)
    daemon = FakeDaemon(
        [
            item("one", ts=1),
            item("group", ts=2, data_extra={"groupInfo": {"groupId": "g=="}}),
            item(ts=3, receiptMessage={"isRead": True}),
            item("two", ts=4, uuid=OTHER_UUID),
        ]
    )
    assert adapter_for(daemon).poll_once(account) == 4
    ((url, method, params),) = daemon.calls
    assert url == "http://signal-cli:8080/api/v1/rpc"
    assert method == "receive"
    assert params["account"] == OWN_NUMBER
    assert params["timeout"] == RECEIVE_TIMEOUT_SECONDS
    assert params["maxMessages"] == RECEIVE_MAX_MESSAGES == 10
    rows = list(InboundMessage.objects.order_by("message_id"))
    assert [(r.external_id, r.text) for r in rows] == [
        (OTHER_UUID, "two"),
        (SENDER_UUID, "one"),
    ]
    assert {r.message_id for r in rows} == {f"{SENDER_UUID}:1", f"{OTHER_UUID}:4"}


def test_a_redelivered_message_is_deduplicated(make_account):
    account = signal_account(make_account)
    adapter = adapter_for(FakeDaemon([item(ts=7), item(ts=7)]))
    adapter.poll_once(account)
    assert InboundMessage.objects.count() == 1


def test_an_empty_receive_is_a_healthy_poll(make_account):
    assert adapter_for(FakeDaemon([])).poll_once(signal_account(make_account)) == 0


@pytest.mark.parametrize(
    ("daemon", "code"),
    [
        (FakeDaemon(status=500), "refused"),
        (FakeDaemon(status=404), "refused"),
        (FakeDaemon(body=b"not json"), "bad_response"),
        (FakeDaemon(body=b'{"jsonrpc": "2.0", "id": 1}'), "bad_response"),
        (FakeDaemon(body=b'{"jsonrpc": "2.0", "id": 1, "result": {"x": 1}}'), "bad_response"),
        (FakeDaemon(body=b"[1]"), "bad_response"),
        (FakeDaemon(rpc_error=-32601), "unsupported"),
        (FakeDaemon(rpc_error=-32602), "refused"),
        (FakeDaemon(rpc_error=-1), "refused"),
        (FakeDaemon(error=httpx.ReadTimeout("slow " + SENDER_NUMBER)), "timeout"),
        (FakeDaemon(error=httpx.ConnectError("down " + SENDER_NUMBER)), "network"),
    ],
)
def test_failures_are_closed_codes_without_daemon_text(make_account, daemon, code):
    with pytest.raises(SignalError) as caught:
        adapter_for(daemon).poll_once(signal_account(make_account))
    assert caught.value.code == code
    assert str(caught.value) == code
    assert caught.value.__cause__ is None


def test_an_adapter_built_without_a_transport_never_reaches_the_network(make_account):
    """Under the test settings (`CHANNELS_BLOCK_NETWORK`) the default
    transport refuses every call: no test can reach a daemon."""
    with pytest.raises(SignalError) as caught:
        SignalAdapter().poll_once(signal_account(make_account))
    assert caught.value.code == "refused"


def test_the_startup_registry_holds_the_signal_adapter():
    adapter = get_adapter("signal")
    assert isinstance(adapter, SignalAdapter) and adapter.pollable is True


# --- replies ---


def test_a_reply_goes_to_the_peer_uuid_only_and_is_chunked(make_account):
    daemon = FakeDaemon()
    text = "x" * (2 * SIGNAL_MESSAGE_LIMIT + 5)
    adapter_for(daemon).send(signal_account(make_account), SENDER_UUID, text)
    assert daemon.methods() == ["send", "send", "send"]
    for _, _, params in daemon.calls:
        assert params["recipient"] == [SENDER_UUID]
        assert params["account"] == OWN_NUMBER
        assert len(params["message"]) <= SIGNAL_MESSAGE_LIMIT
    assert "".join(p["message"] for _, _, p in daemon.calls) == text


def test_an_empty_reply_is_never_sent_empty(make_account):
    daemon = FakeDaemon()
    adapter_for(daemon).send(signal_account(make_account), SENDER_UUID, "")
    assert daemon.calls[0][2]["message"]


@pytest.mark.parametrize("recipient", [SENDER_NUMBER, "group.abc=", "", "PNI:" + SENDER_UUID])
def test_a_reply_to_anything_but_a_uuid_is_refused_unsent(make_account, recipient):
    daemon = FakeDaemon()
    with pytest.raises(SendFailed) as caught:
        adapter_for(daemon).send(signal_account(make_account), recipient, "hi")
    assert caught.value.code == "bad_recipient"
    assert daemon.calls == []


def test_a_failed_send_is_a_send_failed_code(make_account):
    with pytest.raises(SendFailed) as caught:
        adapter_for(FakeDaemon(rpc_error=-1)).send(signal_account(make_account), SENDER_UUID, "x")
    assert caught.value.code == "refused"


# --- end to end through the registered adapter ---


@pytest.fixture
def registered(monkeypatch):
    """The startup-registered Signal adapter with a fake daemon."""
    adapter = get_adapter("signal")
    daemon = FakeDaemon()
    monkeypatch.setattr(adapter, "_transport", httpx.MockTransport(daemon))
    return daemon


def test_a_paired_peer_gets_a_reply_through_the_daemon(
    make_account, owner, llm, registered, django_capture_on_commit_callbacks
):
    account = signal_account(make_account)
    pair(account, owner, external_id=SENDER_UUID)
    registered.queue = [item("hi there", ts=11)]
    with django_capture_on_commit_callbacks(execute=True):
        get_adapter("signal").poll_once(account)
    sends = [params for _, method, params in registered.calls if method == "send"]
    assert len(sends) == 1 and sends[0]["recipient"] == [SENDER_UUID] and sends[0]["message"]
    assert AuditLog.objects.filter(action="channel.reply", metadata__outcome="sent").exists()


def test_an_unknown_sender_is_a_silent_pairing_request_keyed_on_the_uuid(
    make_account, llm, registered, django_capture_on_commit_callbacks, caplog
):
    """Silent pairing (Signal's default): a request keyed on the UUID, no
    reply, and the sender's number in no row, audit entry or log line."""
    caplog.set_level(logging.DEBUG)
    account = signal_account(make_account)
    assert account.pairing_mode == "silent"
    registered.queue = [item("let me in", ts=21, name=SENDER_NUMBER)]
    with django_capture_on_commit_callbacks(execute=True):
        get_adapter("signal").poll_once(account)
    request = PairingRequest.objects.get()
    assert request.external_id == SENDER_UUID
    assert registered.methods() == ["receive"]  # nothing sent

    stored = []
    for model in (InboundMessage, PairingRequest, ChannelPeer, ChannelAccount):
        stored.extend(json.dumps(row, default=str) for row in model.objects.values())
    stored.extend(json.dumps(a.metadata, default=str) for a in AuditLog.objects.all())
    blob = "\n".join(stored) + caplog.text
    for number in (SENDER_NUMBER, OWN_NUMBER, SENDER_NUMBER.lstrip("+"), OWN_NUMBER.lstrip("+")):
        assert number not in blob


def test_no_phone_number_reaches_a_log_line_on_failures(make_account, caplog, settings):
    caplog.set_level(logging.DEBUG)
    account = signal_account(make_account)
    adapter = get_adapter("signal")
    for daemon in (
        FakeDaemon(status=500),
        FakeDaemon(rpc_error=-1),
        FakeDaemon(error=httpx.ConnectError(SENDER_NUMBER)),
    ):
        adapter._transport = httpx.MockTransport(daemon)
        try:
            Runner(sleep=lambda s: None).run_once()
            with pytest.raises(SendFailed):
                adapter.send(account, SENDER_UUID, "hi")
        finally:
            adapter._transport = None
    account.refresh_from_db()
    assert account.last_error in {"refused", "network"}
    for number in (SENDER_NUMBER, OWN_NUMBER):
        assert number not in caplog.text
        assert number not in account.last_error


def test_one_runner_iteration_polls_the_signal_account(make_account, registered):
    account = signal_account(make_account)
    registered.queue = [item("hi", ts=31)]
    assert Runner(sleep=lambda s: None).run_once() == {account.pk: "ok"}
    account.refresh_from_db()
    assert account.last_ok_at is not None and account.last_error == ""
    assert InboundMessage.objects.filter(account=account).count() == 1


# --- reviewer minors (Phase 16 branch 4) ---


def test_one_envelope_failing_to_store_never_costs_the_rest_of_the_batch(
    make_account, monkeypatch, caplog
):
    """The daemon already acknowledged the whole batch to Signal: an
    unexpected error on one envelope is logged as a closed code (no text,
    no number) and the others are still stored."""
    from channels import ingest

    caplog.set_level(logging.DEBUG)
    real = ingest.accept_envelope

    def flaky(account, envelope):
        if envelope.text == "boom":
            raise RuntimeError("secret text boom " + SENDER_NUMBER)
        return real(account, envelope)

    monkeypatch.setattr(ingest, "accept_envelope", flaky)
    account = signal_account(make_account)
    daemon = FakeDaemon([item("one", ts=1), item("boom", ts=2), item("three", ts=3)])
    assert adapter_for(daemon).poll_once(account) == 3
    assert sorted(InboundMessage.objects.values_list("text", flat=True)) == ["one", "three"]
    assert "internal_error" in caplog.text and "RuntimeError" in caplog.text
    assert "boom" not in caplog.text and SENDER_NUMBER not in caplog.text


def test_a_failing_later_chunk_stops_the_send_and_never_repeats_earlier_ones(make_account):
    daemon = FakeDaemon(
        send_results=[[{"type": "SUCCESS"}], [{"type": "NETWORK_FAILURE"}], [{"type": "SUCCESS"}]]
    )
    text = "a" * SIGNAL_MESSAGE_LIMIT + "b" * SIGNAL_MESSAGE_LIMIT + "c"
    with pytest.raises(SendFailed) as caught:
        adapter_for(daemon).send(signal_account(make_account), SENDER_UUID, text)
    assert caught.value.code == "refused"
    pieces = [params["message"] for _, method, params in daemon.calls if method == "send"]
    assert pieces == ["a" * SIGNAL_MESSAGE_LIMIT, "b" * SIGNAL_MESSAGE_LIMIT]


def test_the_pipeline_audits_a_partial_reply_once_and_never_retries(make_account, monkeypatch):
    """Like every channel: the reply path sends once; a failure is a
    `channel.reply` audit row with the code, not a retry that would resend
    the chunks already delivered."""
    from channels.pipeline import _send

    daemon = FakeDaemon(send_results=[[{"type": "SUCCESS"}], [{"type": "UNREGISTERED_FAILURE"}]])
    monkeypatch.setattr(get_adapter("signal"), "_transport", httpx.MockTransport(daemon))
    account = signal_account(make_account)
    outcome = _send(account, SENDER_UUID, "x" * (SIGNAL_MESSAGE_LIMIT + 1), kind_of_send="turn")
    assert outcome == "refused"
    assert daemon.methods() == ["send", "send"]
    (row,) = AuditLog.objects.filter(action="channel.reply")
    assert row.metadata["outcome"] == "refused"


@pytest.mark.parametrize(
    "results",
    [
        [{"recipientAddress": {"uuid": SENDER_UUID}, "type": "UNREGISTERED_FAILURE"}],
        [{"type": "IDENTITY_FAILURE"}],
        [{"type": "SUCCESS"}, {"type": "RATE_LIMIT_FAILURE"}],
        [{"type": None}],
        ["SUCCESS"],
        [],
        "SUCCESS",
    ],
)
def test_any_recipient_result_but_success_is_refused(make_account, results):
    daemon = FakeDaemon(send_results=[results])
    with pytest.raises(SendFailed) as caught:
        adapter_for(daemon).send(signal_account(make_account), SENDER_UUID, "hi")
    assert caught.value.code == "refused"
    assert SENDER_NUMBER not in str(caught.value)


def test_a_send_result_without_per_recipient_results_counts_as_sent(make_account):
    daemon = FakeDaemon(body=b'{"jsonrpc": "2.0", "id": 1, "result": {"timestamp": 5}}')
    adapter_for(daemon).send(signal_account(make_account), SENDER_UUID, "hi")
    assert daemon.methods() == ["send"]

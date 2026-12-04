"""The `wsproto` WebSocket client of the streaming adapters (Phase 16 D4),
against a fake server on 127.0.0.1 (plain `ws://`; no TLS, no network):
handshake, text frames (fragmented too), ping answered, close codes kept,
oversized messages refused, closed codes that never carry the URL."""

import socket
import threading

import pytest
from wsproto import ConnectionType, WSConnection
from wsproto.events import (
    AcceptConnection,
    CloseConnection,
    Ping,
    Pong,
    RejectConnection,
    Request,
    TextMessage,
)

from channels.adapters import wsclient
from channels.adapters.wsclient import WsClosed, connect


class FakeServer:
    """One connection: runs `script(send, events)` after the handshake.
    `reject` answers the upgrade with that HTTP status instead."""

    def __init__(self, script=None, reject=None, with_accept=None):
        self.script = script
        self.reject = reject
        # An event sent in the same `sendall` as the 101 (coalesced).
        self.with_accept = with_accept
        self.received = []
        self.requests = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def url(self, path="/gw?v=10&ticket=TICKET-CANARY"):
        return f"ws://127.0.0.1:{self.port}{path}"

    def _serve(self):
        conn, _ = self.sock.accept()
        conn.settimeout(5)
        ws = WSConnection(ConnectionType.SERVER)

        def send(event):
            conn.sendall(ws.send(event))

        def events():
            data = conn.recv(65536)
            if not data:
                return []
            ws.receive_data(data)
            return list(ws.events())

        try:
            for event in events():
                if isinstance(event, Request):
                    self.requests.append(event)
                    if self.reject:
                        send(RejectConnection(status_code=self.reject))
                        return
                    data = ws.send(AcceptConnection())
                    if self.with_accept is not None:
                        data += ws.send(self.with_accept)
                    conn.sendall(data)
            if self.script:
                self.script(send, events, self)
        except OSError:
            pass
        finally:
            conn.close()
            self.sock.close()


def test_handshake_text_frames_and_a_clean_close():
    def script(send, events, server):
        send(TextMessage(data='{"op":10}'))
        send(TextMessage(data='{"a":', message_finished=False))
        send(TextMessage(data="1}"))
        for event in events():
            if isinstance(event, TextMessage):
                server.received.append(event.data)
        send(CloseConnection(code=4004))
        events()

    server = FakeServer(script)
    conn = connect(server.url(), allow_plain=True)
    assert server.requests[0].target == "/gw?v=10&ticket=TICKET-CANARY"
    assert conn.recv(5) == '{"op":10}'
    assert conn.recv(5) == '{"a":1}'
    conn.send_text('{"op":2}')
    with pytest.raises(WsClosed) as caught:
        while True:
            conn.recv(5)
    assert caught.value.close_code == 4004 and caught.value.code == "closed"
    server.thread.join(5)
    assert server.received == ['{"op":2}']


def test_a_ping_is_answered_and_a_pong_counts_as_activity():
    got = []

    def script(send, events, server):
        send(Ping(payload=b"x"))
        for event in events():
            got.append(type(event).__name__)
        for event in events():
            if isinstance(event, Ping):
                send(Pong(payload=event.payload))
        send(TextMessage(data="done"))
        events()

    server = FakeServer(script)
    conn = connect(server.url(), allow_plain=True)
    before = conn.last_activity
    assert conn.recv(0.3) is None
    conn.ping()
    assert conn.recv(5) == "done"
    assert conn.last_activity >= before
    conn.close()
    server.thread.join(5)
    assert got == ["Pong"]


def test_nothing_within_the_timeout_is_none():
    def script(send, events, server):
        events()

    server = FakeServer(script)
    conn = connect(server.url(), allow_plain=True)
    assert conn.recv(0.05) is None
    conn.close()
    server.thread.join(5)


def test_an_oversized_message_closes_the_connection(monkeypatch):
    monkeypatch.setattr(wsclient, "MAX_MESSAGE_BYTES", 100)

    def script(send, events, server):
        send(TextMessage(data="x" * 500))
        events()

    server = FakeServer(script)
    conn = connect(server.url(), allow_plain=True)
    with pytest.raises(WsClosed) as caught:
        conn.recv(5)
    assert caught.value.code == "too_large"
    server.thread.join(5)


def test_an_oversized_frame_coalesced_with_the_101_fails_recv_not_connect(monkeypatch):
    """The 101 and the first frame in one segment: connect() still returns
    and the first recv() refuses the frame (deterministic, no timing)."""
    monkeypatch.setattr(wsclient, "MAX_MESSAGE_BYTES", 100)
    server = FakeServer(lambda send, events, server: events(), with_accept=TextMessage("x" * 500))
    conn = connect(server.url(), allow_plain=True)
    with pytest.raises(WsClosed) as caught:
        conn.recv(5)
    assert caught.value.code == "too_large"
    server.thread.join(5)


def test_a_small_frame_coalesced_with_the_101_is_the_first_message():
    def script(send, events, server):
        events()

    server = FakeServer(script, with_accept=TextMessage('{"op": 10}'))
    conn = connect(server.url(), allow_plain=True)
    assert conn.recv(5) == '{"op": 10}'
    conn.close()
    server.thread.join(5)


@pytest.mark.parametrize(("status", "code"), [(401, "auth_failed"), (500, "handshake_refused")])
def test_a_refused_upgrade_is_a_closed_code(status, code):
    server = FakeServer(reject=status)
    with pytest.raises(WsClosed) as caught:
        connect(server.url(), allow_plain=True)
    assert caught.value.code == code
    assert "TICKET-CANARY" not in str(caught.value)
    server.thread.join(5)


def test_nothing_listening_is_network_and_never_echoes_the_url():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(WsClosed) as caught:
        connect(f"ws://127.0.0.1:{port}/?ticket=TICKET-CANARY", timeout=2, allow_plain=True)
    assert caught.value.code == "network"
    assert "TICKET-CANARY" not in repr(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://slack.com/x",
        "wss://",
        "gateway.discord.gg",
        "ws://gateway.discord.gg/",  # plain text without allow_plain
        "wss://gateway.discord.gg:notaport/",
    ],
)
def test_only_tls_websocket_urls_are_dialled(url):
    with pytest.raises(WsClosed) as caught:
        connect(url)
    assert caught.value.code == "bad_url"


def test_the_default_tls_context_verifies_the_certificate_and_host(monkeypatch):
    """A self-signed localhost server is refused (`tls_failed`): the default
    context requires a trusted certificate and checks the hostname."""
    import datetime
    import ssl
    import tempfile

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    contexts = []
    real = ssl.create_default_context

    def spy(*args, **kwargs):
        context = real(*args, **kwargs)
        contexts.append(context)
        return context

    monkeypatch.setattr(wsclient.ssl, "create_default_context", spy)

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    with tempfile.NamedTemporaryFile(suffix=".pem") as pem:
        pem.write(cert.public_bytes(serialization.Encoding.PEM))
        pem.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        pem.flush()
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(pem.name)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve():
        conn, _ = listener.accept()
        try:
            server_context.wrap_socket(conn, server_side=True)
        except (OSError, ssl.SSLError):
            pass
        finally:
            conn.close()
            listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    with pytest.raises(WsClosed) as caught:
        connect(f"wss://localhost:{port}/?ticket=TICKET-CANARY", timeout=5)
    thread.join(5)
    assert caught.value.code == "tls_failed"
    assert "TICKET-CANARY" not in repr(caught.value)
    assert contexts and contexts[0].check_hostname is True
    assert contexts[0].verify_mode == ssl.CERT_REQUIRED

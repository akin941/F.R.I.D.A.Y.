"""Phase 17 D4: the browser's egress proxy (`connectors.docker.egress_proxy`)
-- the per-call registry, the decision (owner allowlist + public-address
SSRF guard, pinned dial) and the real handler served in-process on
loopback, with a fake resolver and a fake dialler that records the address
it was asked for and connects to a local echo socket instead. No test
reaches the network or the real sidecar."""

import base64
import json
import socket
import threading

import pytest

from connectors.docker import egress_proxy as proxy
from connectors.docker.egress_proxy import CallRegistry, Refused, decide

TOKEN = "t" * 40
CALL_ID = "a" * 32
SECRET = "s" * 40
PUBLIC = "93.184.216.34"


def _resolver(dns):
    def resolve(host, port, type=None):  # noqa: A002 -- getaddrinfo's own name
        answers = dns.get(host)
        if callable(answers):
            answers = answers()
        if not answers:
            raise socket.gaierror("no such host")
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port),
            )
            for ip in answers
        ]

    return resolve


def _call(hosts=(("example.org", False),)):
    registry = CallRegistry()
    registry.register(
        {
            "call_id": CALL_ID,
            "secret": SECRET,
            "ttl": 30,
            "hosts": [{"host": h, "include_subdomains": s} for h, s in hosts],
        }
    )
    call, _ = registry.authenticate(_basic())
    return call


def _basic(call_id=CALL_ID, secret=SECRET):
    return "Basic " + base64.b64encode(f"{call_id}:{secret}".encode()).decode()


# --- the decision: SSRF and the allowlist ---


@pytest.mark.parametrize(
    "addresses, code",
    [
        (["10.0.0.1"], "private_address"),
        (["172.16.5.4"], "private_address"),
        (["192.168.1.1"], "private_address"),
        (["127.0.0.1"], "private_address"),
        (["169.254.169.254"], "private_address"),  # cloud metadata, link-local
        (["100.64.0.1"], "private_address"),  # CGNAT
        (["0.0.0.0"], "private_address"),
        (["224.0.0.1"], "private_address"),  # multicast
        (["::1"], "private_address"),
        (["fc00::1"], "private_address"),  # ULA
        (["fe80::1"], "private_address"),  # link-local v6
        (["::ffff:10.0.0.1"], "private_address"),  # IPv4-mapped
        (["64:ff9b::a00:1"], "private_address"),  # NAT64-embedded 10.0.0.1
        (["2002:a00:1::1"], "private_address"),  # 6to4-embedded 10.0.0.1
        ([PUBLIC, "10.0.0.1"], "private_address"),  # one private answer refuses
        ([], "dns_failed"),
    ],
)
def test_private_addresses_are_refused(addresses, code):
    with pytest.raises(Refused) as exc:
        decide(_call(), "example.org", 443, resolver=_resolver({"example.org": addresses}))
    assert exc.value.code == code


@pytest.mark.parametrize(
    "host, port, code",
    [
        ("example.org", 8080, "port"),
        ("example.org", 22, "port"),
        ("10.0.0.1", 443, "ip_literal"),
        ("127.0.0.1", 80, "ip_literal"),
        ("::1", 443, "ip_literal"),
        ("localhost", 443, "bad_host"),
        ("intranet", 443, "bad_host"),
        ("example.net", 443, "host_not_allowed"),
        ("www.example.org", 443, "host_not_allowed"),  # no subdomains registered
        ("evilexample.org", 443, "host_not_allowed"),
    ],
)
def test_ports_literals_and_hosts_off_the_allowlist_are_refused(host, port, code):
    dns = {"example.org": [PUBLIC], "example.net": [PUBLIC], "www.example.org": [PUBLIC]}
    with pytest.raises(Refused) as exc:
        decide(_call(), host, port, resolver=_resolver(dns))
    assert exc.value.code == code


def test_subdomains_only_when_registered_and_on_a_dot_boundary():
    call = _call(hosts=(("example.org", True),))
    dns = {"cdn.example.org": [PUBLIC], "badexample.org": [PUBLIC]}
    assert decide(call, "cdn.example.org", 443, resolver=_resolver(dns)) == (
        "cdn.example.org",
        PUBLIC,
    )
    with pytest.raises(Refused):
        decide(call, "badexample.org", 443, resolver=_resolver(dns))


def test_the_validated_address_is_the_one_returned_no_rebinding():
    answers = iter([[PUBLIC], ["10.0.0.1"]])
    resolver = _resolver({"example.org": lambda: next(answers)})
    host, address = decide(_call(), "example.org", 443, resolver=resolver)
    assert address == PUBLIC  # dialled as-is; a second (private) answer is never asked for


@pytest.mark.parametrize(
    "authority",
    ["user:pw@example.org:443", "[::1]:443", "example.org", "example.org:x", "example.org/x:443"],
)
def test_bad_connect_targets_are_refused(authority):
    with pytest.raises(Refused):
        proxy.parse_authority(authority)


# --- the registry ---


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"call_id": "short", "secret": SECRET, "ttl": 30, "hosts": []},
        {"call_id": CALL_ID, "secret": "short", "ttl": 30, "hosts": []},
        {"call_id": CALL_ID, "secret": SECRET, "ttl": 61, "hosts": []},
        {"call_id": CALL_ID, "secret": SECRET, "ttl": 0, "hosts": []},
        {"call_id": CALL_ID, "secret": SECRET, "ttl": True, "hosts": []},
        {"call_id": CALL_ID, "secret": SECRET, "ttl": 30, "hosts": [{"host": "10.0.0.1"}]},
        {"call_id": CALL_ID, "secret": SECRET, "ttl": 30, "hosts": [{"host": "localhost"}]},
        {
            "call_id": CALL_ID,
            "secret": SECRET,
            "ttl": 30,
            "hosts": [{"host": "example.org", "include_subdomains": "yes"}],
        },
    ],
)
def test_malformed_registrations_are_refused(body):
    with pytest.raises(Refused):
        CallRegistry().register(body)


def test_a_call_expires_with_its_ttl_and_a_wrong_secret_is_refused():
    now = [1000.0]
    registry = CallRegistry(clock=lambda: now[0])
    registry.register(
        {"call_id": CALL_ID, "secret": SECRET, "ttl": 60, "hosts": [{"host": "example.org"}]}
    )
    assert registry.authenticate(_basic())[0] is not None
    assert registry.authenticate(_basic(secret="x" * 40))[0] is None
    assert registry.authenticate("Bearer whatever")[0] is None
    assert registry.authenticate("Basic !!!")[0] is None
    now[0] += 61
    assert registry.authenticate(_basic())[0] is None
    assert len(registry) == 0


def test_withdrawn_calls_are_gone():
    registry = CallRegistry()
    registry.register({"call_id": CALL_ID, "secret": SECRET, "ttl": 30, "hosts": []})
    assert registry.withdraw(CALL_ID)
    assert registry.authenticate(_basic())[0] is None


# --- the real handler, in-process on loopback ---


class Echo:
    """A loopback socket that answers whatever it receives with `OK:` +
    the first chunk -- the stand-in for an upstream site."""

    def __init__(self):
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.received = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            with conn:
                data = conn.recv(65536)
                self.received.append(data)
                conn.sendall(b"OK:" + data[:40])

    @property
    def address(self):
        return self.listener.getsockname()


@pytest.fixture
def server():
    echo = Echo()
    dialled = []

    def dial(address, timeout):
        dialled.append(address)
        return socket.create_connection(echo.address, timeout=timeout)

    dns = {"example.org": [PUBLIC], "private.example.org": ["10.1.2.3"], "example.net": [PUBLIC]}
    instance = proxy.EgressProxy(("127.0.0.1", 0), token=TOKEN, resolver=_resolver(dns), dial=dial)
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    instance.dialled = dialled
    instance.echo = echo
    yield instance
    instance.shutdown()
    instance.server_close()
    echo.listener.close()


def _raw(server, data, *, read_all=False):
    with socket.create_connection(server.server_address, timeout=5) as sock:
        sock.sendall(data)
        chunks = []
        while True:
            try:
                chunk = sock.recv(65536)
            except TimeoutError:
                break
            if not chunk:
                break
            chunks.append(chunk)
            if not read_all and b"\r\n\r\n" in b"".join(chunks):
                break
        return b"".join(chunks)


def _register(server, hosts=("example.org",), token=TOKEN):
    body = json.dumps(
        {
            "call_id": CALL_ID,
            "secret": SECRET,
            "ttl": 30,
            "hosts": [{"host": h, "include_subdomains": False} for h in hosts],
        }
    ).encode()
    head = (
        f"POST /calls HTTP/1.1\r\nHost: egress-proxy\r\nAuthorization: Bearer {token}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    ).encode()
    return _raw(server, head + body, read_all=True)


def _connect(server, target, auth=None):
    auth = _basic() if auth is None else auth
    request = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
    if auth:
        request += f"Proxy-Authorization: {auth}\r\n"
    return _raw(server, (request + "\r\n").encode())


def _status(response):
    return int(response.split(b" ", 2)[1])


def test_the_control_api_needs_the_proxy_token(server):
    assert _status(_register(server, token="w" * 40)) == 401
    assert _status(_register(server)) == 201


def test_an_unregistered_or_unauthenticated_connect_gets_407(server):
    response = _connect(server, "example.org:443")
    assert _status(response) == 407
    _register(server)
    response = _connect(server, "example.org:443", auth="")
    assert _status(response) == 407
    assert b'Proxy-Authenticate: Basic realm="friday"' in response
    assert _status(_connect(server, "example.org:443", auth=_basic(secret="x" * 40))) == 407
    assert server.dialled == []


@pytest.mark.parametrize(
    "target",
    [
        "10.0.0.1:443",
        "127.0.0.1:443",
        "169.254.169.254:80",
        "private.example.org:443",
        "example.net:443",
        "example.org:8443",
        "localhost:443",
    ],
)
def test_a_refused_connect_is_403_and_dials_nothing(server, target, caplog):
    _register(server)
    with caplog.at_level("INFO", logger="friday.egress"):
        response = _connect(server, target)
    assert _status(response) == 403
    assert server.dialled == []
    assert any("egress deny" in record.getMessage() for record in caplog.records)


def test_an_allowed_connect_tunnels_to_the_pinned_address(server, caplog):
    _register(server)
    with caplog.at_level("INFO", logger="friday.egress"):
        with socket.create_connection(server.server_address, timeout=5) as sock:
            sock.sendall(
                f"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n"
                f"Proxy-Authorization: {_basic()}\r\n\r\n".encode()
            )
            head = sock.recv(1024)
            assert _status(head) == 200
            sock.sendall(b"hello-tls")
            assert sock.recv(1024) == b"OK:hello-tls"
    assert server.dialled == [(PUBLIC, 443)]
    lines = [r.getMessage() for r in caplog.records]
    assert any(line.startswith("egress allow") and "host=example.org" in line for line in lines)


def test_plain_http_is_forwarded_without_proxy_credentials(server):
    _register(server)
    request = (
        "GET http://example.org/page?q=1 HTTP/1.1\r\nHost: example.org\r\n"
        f"Proxy-Authorization: {_basic()}\r\nProxy-Connection: keep-alive\r\n\r\n"
    ).encode()
    response = _raw(server, request, read_all=True)
    assert response.startswith(b"OK:GET /page?q=1 HTTP/1.1")
    (sent,) = server.echo.received
    assert b"Proxy-Authorization" not in sent and SECRET.encode() not in sent
    assert b"Host: example.org\r\n" in sent and b"Connection: close" in sent
    assert server.dialled == [(PUBLIC, 80)]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.net/",
        "http://10.0.0.1/",
        "http://private.example.org/",
        "http://user:pw@example.org/",
        "https://example.org/",
        "http://example.org:8080/",
    ],
)
def test_refused_plain_http_is_403(server, url):
    _register(server)
    request = (f"GET {url} HTTP/1.1\r\nHost: x\r\nProxy-Authorization: {_basic()}\r\n\r\n").encode()
    assert _status(_raw(server, request, read_all=True)) == 403
    assert server.dialled == []


def test_a_withdrawn_call_can_no_longer_connect(server):
    _register(server)
    delete = (
        f"DELETE /calls/{CALL_ID} HTTP/1.1\r\nHost: egress-proxy\r\n"
        f"Authorization: Bearer {TOKEN}\r\n\r\n"
    ).encode()
    assert _status(_raw(server, delete, read_all=True)) == 204
    assert _status(_connect(server, "example.org:443")) == 407


def test_the_proxy_refuses_to_start_without_a_token():
    with pytest.raises(ValueError):
        proxy.EgressProxy(("127.0.0.1", 0), token="short")


# --- review hardening: one plain-http request per connection; bounded threads ---


class KeepAlive:
    """An upstream that answers the first request with a complete
    `Content-Length` response and keeps the connection open, recording
    every byte it receives afterwards (the stand-in for a keep-alive site
    that would happily serve a second request)."""

    def __init__(self):
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.received = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(1.5)
                first = True
                while True:
                    try:
                        data = conn.recv(65536)
                    except OSError:
                        break
                    if not data:
                        break
                    self.received.append(data)
                    if first:
                        first = False
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")

    @property
    def address(self):
        return self.listener.getsockname()


def _drain(sock):
    data = b""
    while True:
        try:
            chunk = sock.recv(1024)
        except OSError:
            return data
        if not chunk:
            return data
        data += chunk


def test_a_second_request_on_the_same_client_connection_is_not_forwarded():
    upstream = KeepAlive()
    dialled = []

    def dial(address, timeout):
        dialled.append(address)
        return socket.create_connection(upstream.address, timeout=timeout)

    instance = proxy.EgressProxy(
        ("127.0.0.1", 0), token=TOKEN, resolver=_resolver({"example.org": [PUBLIC]}), dial=dial
    )
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    try:
        _register(instance)
        first = (
            "GET http://example.org/one HTTP/1.1\r\nHost: example.org\r\n"
            f"Proxy-Authorization: {_basic()}\r\nProxy-Connection: keep-alive\r\n\r\n"
        ).encode()
        second = (
            "GET http://example.org/two HTTP/1.1\r\nHost: example.org\r\n"
            f"Proxy-Authorization: {_basic()}\r\n\r\n"
        ).encode()
        with socket.create_connection(instance.server_address, timeout=5) as sock:
            # Pipelined: both requests in one write ...
            sock.sendall(first + second)
            head = sock.recv(1024)
            assert head.startswith(b"HTTP/1.1 200 OK")
            # ... and another after the answer, as a kept-alive client would.
            try:
                sock.sendall(second)
            except OSError:
                pass
            _drain(sock)
        joined = b"".join(upstream.received)
        assert b"GET /one HTTP/1.1" in joined
        assert b"/two" not in joined
        assert dialled == [(PUBLIC, 80)]
    finally:
        instance.shutdown()
        instance.server_close()
        upstream.listener.close()


def _wait_for(predicate, tries=100):
    for _ in range(tries):
        if predicate():
            return True
        threading.Event().wait(0.05)
    return predicate()


def test_connections_beyond_the_cap_are_closed_at_accept(caplog):
    instance = proxy.EgressProxy(("127.0.0.1", 0), token=TOKEN, max_tunnels=1, control_reserve=1)
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    held = []
    try:
        # Two idle connections take both slots (their handler threads wait
        # for a request line).
        for _ in range(2):
            held.append(socket.create_connection(instance.server_address, timeout=5))
        assert _wait_for(lambda: instance.slots._value == 0)
        with caplog.at_level("INFO", logger="friday.egress"):
            with socket.create_connection(instance.server_address, timeout=5) as extra:
                try:
                    extra.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
                except OSError:
                    pass
                assert _drain(extra) == b""
        assert any("reason=connection_limit" in r.getMessage() for r in caplog.records)
    finally:
        for sock in held:
            sock.close()
    try:
        # The slots come back when the held connections end.
        assert _wait_for(lambda: instance.slots._value == 2)
    finally:
        instance.shutdown()
        instance.server_close()


def test_registration_still_works_with_every_tunnel_busy(server, caplog):
    """Review: page tunnels cannot starve the worker's `/calls` control
    path -- with the tunnel cap reached, a registration and a withdrawal
    still succeed and a further proxied request is 503 `tunnel_limit`."""
    held = 0
    while server.tunnels.acquire(blocking=False):
        held += 1
    assert held == proxy.MAX_TUNNELS
    try:
        assert _status(_register(server)) == 201
        with caplog.at_level("INFO", logger="friday.egress"):
            assert _status(_connect(server, "example.org:443")) == 503
        assert server.dialled == []
        assert any("reason=tunnel_limit" in r.getMessage() for r in caplog.records)
        delete = (
            f"DELETE /calls/{CALL_ID} HTTP/1.1\r\nHost: egress-proxy\r\n"
            f"Authorization: Bearer {TOKEN}\r\n\r\n"
        ).encode()
        assert _status(_raw(server, delete, read_all=True)) == 204
    finally:
        for _ in range(held):
            server.tunnels.release()


def test_the_accept_cap_keeps_a_control_reserve():
    assert proxy.MAX_CONNECTIONS == proxy.MAX_TUNNELS + proxy.CONTROL_RESERVE
    assert proxy.CONTROL_RESERVE >= 4 and proxy.MAX_CONNECTIONS < 128  # pids_limit

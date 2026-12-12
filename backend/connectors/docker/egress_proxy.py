"""The browser's egress proxy (Phase 17 D4, ADR-021 decision 6).

Runs ONLY inside the `egress-proxy` sidecar (compose profile `browser`) --
never in web or worker. It sits on the internal `browser` network (shared
with the `browser` sidecar and the worker) and on its own `browser-egress`
network; the `browser` sidecar has no other way out, so every request
Chromium makes -- the page, every subresource, every WebSocket -- passes
here. Standard library only, plus `connectors.http_guard` (itself pure
stdlib), copied into the image.

**Per-call registration.** Before each browser call the worker registers
`{call_id, secret, hosts, ttl}` with `POST /calls`, authenticated with
`BROWSER_PROXY_TOKEN` (held only by the worker and this sidecar -- not by
the browser). `hosts` is the owner's current allowlist; `ttl` is at most
`MAX_TTL` (60 s); the worker withdraws it (`DELETE /calls/<id>`) when the
call ends. Chromium authenticates as `Proxy-Authorization: Basic
call_id:secret` (a random per-call secret); an unknown, expired or wrong
credential gets 407.

**Every request** (`CONNECT host:port`, or an absolute-form `http://` GET
for plain http) is allowed only when:

- the port is 80 or 443;
- the host is a DNS name (`http_guard.check_host`: no IP literal, no
  single-label name, no userinfo) **on the call's allowlist** (exact, or a
  subdomain of an entry registered with `include_subdomains`);
- **every** resolved address is public (`http_guard.resolve_public`:
  private, loopback, link-local, CGNAT, multicast, IPv4-mapped/NAT64/6to4/
  Teredo-embedded private all refused), and the connection goes to that
  validated address (pinned: a DNS answer that changes later is never
  used -- no rebinding).

A plain-http request is carried **exactly once**: the proxy forwards that
one request (`Connection: close` upstream), relays the response and closes
the client connection -- a second, pipelined or kept-alive request on the
same client connection is never forwarded to the first host's pinned
address. At most `MAX_TUNNELS` proxied requests (page tunnels) run at
once; the accept cap is `MAX_TUNNELS + CONTROL_RESERVE` connections (one
thread each, below the sidecar's `pids_limit`), so `CONTROL_RESERVE`
connections always remain for the worker's `/calls` registration and
withdrawal even with every tunnel busy. A connection beyond the accept cap
is closed at once (`connection_limit`), a proxied request beyond the
tunnel cap is 503 (`tunnel_limit`), and a connection must send its request
line within `HEADER_TIMEOUT`, so idle sockets cannot hold slots for long.
(Chromium itself opens at most 32 sockets per proxy.)

Everything else is 403 with a closed reason. Each decision is logged as
one line (`egress allow|deny`, call id prefix, host, port, reason) -- never
a path, query, header or body; the owner's go/no-go reads this log for
unexpected egress. Tunnels close after `IDLE_TIMEOUT` of silence or
`TUNNEL_MAX_BYTES`.

Configuration (environment of the sidecar's compose service):

- `BROWSER_PROXY_TOKEN` -- the registration bearer (>= 32 characters;
  the proxy refuses to start without it)
- `EGRESS_PROXY_PORT` -- listen port (default 3128; no published port)

Entry point: `python -m connectors.docker.egress_proxy`.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import select
import socket
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from connectors import http_guard

logger = logging.getLogger("friday.egress")

ALLOWED_PORTS = frozenset({80, 443})
MAX_TTL = 60
MAX_CALLS = 32
MAX_HOSTS = 50
TOKEN_MIN_CHARS = 32
SECRET_MIN_CHARS = 32
CONTROL_BODY_MAX = 16_384
FORWARD_BODY_MAX = 1_048_576
CONNECT_TIMEOUT = 10.0
IDLE_TIMEOUT = 30.0
TUNNEL_MAX_BYTES = 50 * 1024 * 1024
# Concurrent page tunnels / proxied requests, plus connections kept for the
# worker's control API; together below the sidecar's `pids_limit` (128).
MAX_TUNNELS = 64
CONTROL_RESERVE = 8
MAX_CONNECTIONS = MAX_TUNNELS + CONTROL_RESERVE
# The request line and headers must arrive this fast.
HEADER_TIMEOUT = 10.0
CALL_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


class Refused(Exception):
    """A request the proxy will not carry; `code` is a closed reason."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def host_allowed(host: str, hosts) -> bool:
    """The allowlist rule (the same as `connectors.browser_hosts.
    host_covered`): an exact match, or a subdomain of an entry that
    includes subdomains, on a dot boundary."""
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    for entry, subdomains in hosts:
        if host == entry or (subdomains and host.endswith("." + entry)):
            return True
    return False


@dataclass(frozen=True)
class Call:
    secret_sha256: bytes
    hosts: tuple
    expires: float


class CallRegistry:
    """The live per-call allowlists (in memory; a restart drops them all,
    which only fails the calls in flight)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._calls: dict[str, Call] = {}
        self._lock = threading.Lock()

    def _expire(self):
        now = self._clock()
        for call_id in [k for k, call in self._calls.items() if call.expires <= now]:
            del self._calls[call_id]

    def register(self, body) -> None:
        if not isinstance(body, dict):
            raise Refused("bad_request")
        call_id, secret = body.get("call_id"), body.get("secret")
        ttl, hosts = body.get("ttl"), body.get("hosts")
        if not isinstance(call_id, str) or not CALL_ID_RE.match(call_id):
            raise Refused("bad_request")
        if not isinstance(secret, str) or not SECRET_MIN_CHARS <= len(secret) <= 128:
            raise Refused("bad_request")
        if not isinstance(ttl, int) or isinstance(ttl, bool) or not 1 <= ttl <= MAX_TTL:
            raise Refused("bad_request")
        if not isinstance(hosts, list) or len(hosts) > MAX_HOSTS:
            raise Refused("bad_request")
        entries = []
        for item in hosts:
            if not isinstance(item, dict) or not isinstance(
                item.get("include_subdomains", False), bool
            ):
                raise Refused("bad_request")
            try:
                host = http_guard.check_host(item.get("host"))
            except http_guard.GuardRefused:
                raise Refused("bad_request") from None
            entries.append((host, item.get("include_subdomains", False)))
        call = Call(
            secret_sha256=hashlib.sha256(secret.encode()).digest(),
            hosts=tuple(entries),
            expires=self._clock() + ttl,
        )
        with self._lock:
            self._expire()
            if call_id not in self._calls and len(self._calls) >= MAX_CALLS:
                raise Refused("busy")
            self._calls[call_id] = call

    def withdraw(self, call_id) -> bool:
        with self._lock:
            return self._calls.pop(call_id, None) is not None

    def authenticate(self, header):
        """The live `Call` a `Proxy-Authorization: Basic id:secret` header
        names, or None (constant-time secret comparison)."""
        if not isinstance(header, str) or not header.startswith("Basic "):
            return None, ""
        try:
            raw = base64.b64decode(header[6:].strip(), validate=True).decode("ascii")
        except (ValueError, UnicodeDecodeError):
            return None, ""
        call_id, _, secret = raw.partition(":")
        if not CALL_ID_RE.match(call_id):
            return None, ""
        with self._lock:
            self._expire()
            call = self._calls.get(call_id)
        if call is None:
            return None, call_id
        digest = hashlib.sha256(secret.encode()).digest()
        if not hmac.compare_digest(digest, call.secret_sha256):
            return None, call_id
        return call, call_id

    def __len__(self):
        with self._lock:
            self._expire()
            return len(self._calls)


def parse_authority(value):
    """`(host, port)` of a CONNECT target `host:port`. No userinfo, no
    bracketed IPv6 literal (IP literals are refused anyway)."""
    if not isinstance(value, str) or "@" in value or "[" in value or "/" in value:
        raise Refused("bad_target")
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdigit() or len(port) > 5:
        raise Refused("bad_target")
    return host, int(port)


def decide(call, host, port, *, resolver=socket.getaddrinfo):
    """`(host, address)` to dial for `host:port` under `call`, or
    `Refused(code)`. The address is the validated one: dial it, never the
    name again."""
    if port not in ALLOWED_PORTS:
        raise Refused("port")
    try:
        host = http_guard.check_host(host)
    except http_guard.GuardRefused as exc:
        raise Refused(exc.code) from None
    if not host_allowed(host, call.hosts):
        raise Refused("host_not_allowed")
    try:
        address = http_guard.resolve_public(host, resolver=resolver)
    except http_guard.GuardRefused as exc:
        raise Refused(exc.code) from None
    return host, address


def log_decision(allowed, call_id, host, port, reason=""):
    logger.info(
        "egress %s call=%s host=%s port=%s%s",
        "allow" if allowed else "deny",
        (call_id or "-")[:8],
        (host or "-")[:253],
        port,
        f" reason={reason}" if reason else "",
    )


def _relay_response(upstream, client, *, idle=IDLE_TIMEOUT, cap=TUNNEL_MAX_BYTES):
    """One direction only: the upstream's answer to the one forwarded
    request, until the upstream closes (it was sent `Connection: close`),
    `idle` seconds pass or `cap` bytes have moved. Nothing the client sends
    afterwards is read, let alone forwarded."""
    moved = 0
    upstream.settimeout(idle)
    while moved < cap:
        try:
            data = upstream.recv(65536)
        except OSError:
            return
        if not data:
            return
        try:
            client.sendall(data)
        except OSError:
            return
        moved += len(data)


def _pipe(a, b, *, idle=IDLE_TIMEOUT, cap=TUNNEL_MAX_BYTES):
    """Relay bytes both ways until either side closes, `idle` seconds pass
    without traffic, or `cap` bytes have moved."""
    moved = 0
    sockets = [a, b]
    while moved < cap:
        readable, _, errored = select.select(sockets, [], sockets, idle)
        if errored or not readable:
            return
        for sock in readable:
            try:
                data = sock.recv(65536)
            except OSError:
                return
            if not data:
                return
            other = b if sock is a else a
            try:
                other.sendall(data)
            except OSError:
                return
            moved += len(data)


class ProxyHandler(BaseHTTPRequestHandler):
    server_version = "friday-egress"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = HEADER_TIMEOUT

    def log_message(self, format, *args):  # noqa: A002 -- stdlib signature
        # Never the request line: it carries paths and queries.
        return

    # --- responses ---

    def _send(self, status, body=None, *, headers=None):
        payload = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        if payload and self.command != "HEAD":
            self.wfile.write(payload)
        self.close_connection = True

    def _deny(self, call_id, host, port, code):
        log_decision(False, call_id, host, port, code)
        self._send(403, {"error": code})

    def _challenge(self, call_id=""):
        log_decision(False, call_id, "-", "-", "proxy_auth")
        self._send(
            407, {"error": "proxy_auth"}, headers={"Proxy-Authenticate": 'Basic realm="friday"'}
        )

    # --- control: the worker's registrations ---

    def _control_authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        expected = f"Bearer {self.server.token}"
        return hmac.compare_digest(header.encode(), expected.encode())

    def _control(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz" and self.command == "GET":
            return self._send(200, {"ok": True})
        if not self._control_authorized():
            return self._send(401, {"error": "unauthorized"})
        if path == "/calls" and self.command == "POST":
            length = self.headers.get("Content-Length", "")
            if not length.isdigit() or int(length) > CONTROL_BODY_MAX:
                return self._send(400, {"error": "bad_request"})
            try:
                body = json.loads(self.rfile.read(int(length)) or b"null")
                self.server.registry.register(body)
            except ValueError:
                return self._send(400, {"error": "bad_request"})
            except Refused as exc:
                return self._send(503 if exc.code == "busy" else 400, {"error": exc.code})
            return self._send(201, {"ok": True})
        if path.startswith("/calls/") and self.command == "DELETE":
            call_id = path[len("/calls/") :]
            if not CALL_ID_RE.match(call_id):
                return self._send(400, {"error": "bad_request"})
            self.server.registry.withdraw(call_id)
            return self._send(204)
        return self._send(404, {"error": "not_found"})

    # --- proxying ---

    def _call(self):
        call, call_id = self.server.registry.authenticate(
            self.headers.get("Proxy-Authorization", "")
        )
        if call is None:
            self._challenge(call_id)
        return call, call_id

    def _dial(self, address, port):
        return self.server.dial((address, port), timeout=CONNECT_TIMEOUT)

    def _tunnel_slot(self, call_id):
        """A page tunnel's slot, or a 503 (`tunnel_limit`): the last
        `CONTROL_RESERVE` connections stay free for `/calls`."""
        if self.server.tunnels.acquire(blocking=False):
            return True
        log_decision(False, call_id, "-", "-", "tunnel_limit")
        self._send(503, {"error": "tunnel_limit"})
        return False

    def do_CONNECT(self):  # noqa: N802 -- stdlib naming
        call, call_id = self._call()
        if call is None:
            return
        if not self._tunnel_slot(call_id):
            return
        try:
            self._connect(call, call_id)
        finally:
            self.server.tunnels.release()

    def _connect(self, call, call_id):
        try:
            host, port = parse_authority(self.path)
            host, address = decide(call, host, port, resolver=self.server.resolver)
        except Refused as exc:
            return self._deny(call_id, self.path.rpartition(":")[0], "-", exc.code)
        try:
            upstream = self._dial(address, port)
        except OSError:
            return self._deny(call_id, host, port, "connect_failed")
        log_decision(True, call_id, host, port)
        with upstream:
            self.send_response(200, "Connection Established")
            self.end_headers()
            self.wfile.flush()
            _pipe(self.connection, upstream)
        self.close_connection = True

    def _forward_http(self):
        call, call_id = self._call()
        if call is None:
            return
        if not self._tunnel_slot(call_id):
            return
        try:
            self._forward(call, call_id)
        finally:
            self.server.tunnels.release()

    def _forward(self, call, call_id):
        try:
            parts = urlsplit(self.path)
            port = parts.port or 80
        except ValueError:
            return self._deny(call_id, "-", "-", "bad_target")
        if parts.scheme != "http" or parts.username is not None or parts.password is not None:
            return self._deny(call_id, parts.hostname, port, "bad_target")
        try:
            host, address = decide(call, parts.hostname or "", port, resolver=self.server.resolver)
        except Refused as exc:
            return self._deny(call_id, parts.hostname, port, exc.code)
        if self.headers.get("Transfer-Encoding"):
            return self._deny(call_id, host, port, "chunked_body")
        length = self.headers.get("Content-Length", "0") or "0"
        if not length.isdigit() or int(length) > FORWARD_BODY_MAX:
            return self._deny(call_id, host, port, "body_too_large")
        body = self.rfile.read(int(length)) if int(length) else b""
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        lines = [f"{self.command} {target} HTTP/1.1"]
        lines.append(f"Host: {host}" + (f":{port}" if port != 80 else ""))
        for name, value in self.headers.items():
            if name.lower() in _HOP_HEADERS or name.lower() == "host":
                continue
            lines.append(f"{name}: {value}")
        lines.append("Connection: close")
        try:
            upstream = self._dial(address, port)
        except OSError:
            return self._deny(call_id, host, port, "connect_failed")
        log_decision(True, call_id, host, port)
        # Exactly one request per client connection: whatever happens next,
        # the connection closes after this answer, so a pipelined or
        # kept-alive second request never reaches the pinned address.
        self.close_connection = True
        with upstream:
            try:
                upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body)
            except (OSError, UnicodeEncodeError):
                return
            _relay_response(upstream, self.connection)

    def _dispatch(self):
        if self.path.startswith("/"):
            return self._control()
        return self._forward_http()

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_OPTIONS = do_PATCH = _dispatch  # noqa: N815


class EgressProxy(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        *,
        token,
        registry=None,
        resolver=socket.getaddrinfo,
        dial=None,
        max_tunnels=MAX_TUNNELS,
        control_reserve=CONTROL_RESERVE,
    ):
        if not isinstance(token, str) or len(token) < TOKEN_MIN_CHARS:
            raise ValueError("BROWSER_PROXY_TOKEN must be at least 32 characters.")
        self.token = token
        self.registry = registry or CallRegistry()
        self.resolver = resolver
        self.dial = dial or socket.create_connection
        self.slots = threading.BoundedSemaphore(max_tunnels + control_reserve)
        self.tunnels = threading.BoundedSemaphore(max_tunnels)
        super().__init__(address, ProxyHandler)

    def process_request(self, request, client_address):
        """Bounded threads: a connection beyond the accept cap is closed
        at once (logged, never queued)."""
        if not self.slots.acquire(blocking=False):
            log_decision(False, "", "-", "-", "connection_limit")
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    token = os.environ.get("BROWSER_PROXY_TOKEN", "")
    port = int(os.environ.get("EGRESS_PROXY_PORT", "3128"))
    server = EgressProxy(("0.0.0.0", port), token=token)  # noqa: S104 -- internal network only
    logger.info("egress proxy listening on %s", port)
    server.serve_forever()


if __name__ == "__main__":
    main()

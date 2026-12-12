"""A small synchronous WebSocket client over `wsproto` (Phase 16 D4).

The Discord gateway and Slack Socket Mode are both outbound `wss://`
connections that exchange JSON text frames. Friday already pins `wsproto`
(sans-I/O, RFC 6455; `docs/mcp/dependencies/node-gateway.md`) and keeps the
`websockets` package out of the dependency set on purpose, so this module
drives `wsproto` over a plain `socket` + `ssl` (system trust store, hostname
checked) instead of adding a second WebSocket library.

- `connect(url)` dials out, completes the handshake and returns a
  `WsConnection`; nothing here listens.
- `WsConnection.recv(timeout)` returns the next complete text message, or
  None when nothing arrived in time; it answers pings itself and stamps
  `last_activity` on every frame (pongs included).
- Every failure is `WsClosed` with a closed `code` (`network`, `timeout`,
  `closed`, `protocol_error`, `too_large`, `handshake_refused`,
  `auth_failed`, `tls_failed`, `bad_url`) and, for a close frame, the peer's
  `close_code`. No exception carries the URL: Slack's Socket Mode URL holds
  a connection ticket.
- A message larger than `MAX_MESSAGE_BYTES` closes the connection (1009):
  the `channels` process runs in 256 MB. Frames are only processed inside
  `recv()` (never during `connect()`), so the outcome does not depend on
  whether the first frame shared a TCP segment with the 101.
"""

import socket
import ssl
import time
from urllib.parse import urlsplit

from wsproto import ConnectionType, WSConnection
from wsproto.events import (
    AcceptConnection,
    BytesMessage,
    CloseConnection,
    Ping,
    RejectConnection,
    Request,
    TextMessage,
)
from wsproto.utilities import ProtocolError

from channels.adapters.base import ChannelError

CONNECT_TIMEOUT_SECONDS = 10.0
SEND_TIMEOUT_SECONDS = 10.0
MAX_MESSAGE_BYTES = 1024 * 1024
_RECV_BYTES = 65536


class WsClosed(ChannelError):
    """The WebSocket is gone (or never opened). `code` is closed;
    `close_code` is the peer's close-frame code when there was one."""

    def __init__(self, code="closed", close_code=None):
        super().__init__(code)
        self.close_code = close_code


class WsConnection:
    def __init__(self, sock, ws, *, monotonic=time.monotonic):
        self._sock = sock
        self._ws = ws
        self._monotonic = monotonic
        self._pending = []
        self._parts = []
        self._size = 0
        self._close_code = None
        self._closed = False
        self.last_activity = monotonic()

    # --- sending ---

    def _send(self, event):
        if self._closed:
            raise WsClosed("closed", self._close_code)
        try:
            data = self._ws.send(event)
        except ProtocolError:
            raise WsClosed("closed", self._close_code) from None
        if data:
            try:
                self._sock.settimeout(SEND_TIMEOUT_SECONDS)
                self._sock.sendall(data)
            except TimeoutError:
                raise WsClosed("timeout") from None
            except OSError:
                raise WsClosed("network") from None

    def send_text(self, text):
        self._send(TextMessage(data=text))

    def ping(self):
        self._send(Ping(payload=b"friday"))

    def close(self, code=1000):
        """Best effort: send a close frame, then drop the socket."""
        if not self._closed:
            try:
                self._send(CloseConnection(code=code))
            except ChannelError:
                pass
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass

    # --- receiving ---

    def recv(self, timeout):
        """The next complete text message, or None after `timeout` seconds
        without one. Raises `WsClosed`."""
        deadline = self._monotonic() + max(0.0, timeout)
        if not self._closed:
            # Events already buffered (frames that came with the 101 or
            # after the last complete message) before the first socket read.
            self._drain()
        while True:
            if self._pending:
                return self._pending.pop(0)
            if self._close_code is not None or self._closed:
                raise WsClosed("closed", self._close_code)
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return None
            try:
                self._sock.settimeout(remaining)
                data = self._sock.recv(_RECV_BYTES)
            except TimeoutError:
                return None
            except ssl.SSLWantReadError:
                continue
            except OSError:
                self._closed = True
                raise WsClosed("network") from None
            if not data:
                self._closed = True
                raise WsClosed("network")
            self._ws.receive_data(data)
            self._drain()

    def _drain(self):
        try:
            for event in self._ws.events():
                self.last_activity = self._monotonic()
                if isinstance(event, TextMessage | BytesMessage):
                    self._size += len(event.data)
                    if self._size > MAX_MESSAGE_BYTES:
                        self.close(1009)
                        raise WsClosed("too_large", 1009)
                    if isinstance(event, TextMessage):
                        self._parts.append(event.data)
                    if event.message_finished:
                        if isinstance(event, TextMessage):
                            self._pending.append("".join(self._parts))
                        # A binary message is not part of either protocol
                        # (JSON encoding only): dropped.
                        self._parts, self._size = [], 0
                elif isinstance(event, Ping):
                    self._send(event.response())
                elif isinstance(event, CloseConnection):
                    self._close_code = event.code
                    try:
                        self._send(event.response())
                    except ChannelError:
                        pass
                    self._closed = True
                    return
        except ProtocolError:
            self.close(1002)
            raise WsClosed("protocol_error") from None


def connect(
    url,
    *,
    ssl_context=None,
    timeout=CONNECT_TIMEOUT_SECONDS,
    monotonic=time.monotonic,
    allow_plain=False,
):
    """Dial `url` and complete the WebSocket handshake. Only `wss://`
    (TLS, system trust store, hostname checked) unless `allow_plain=True`,
    which only the localhost test server passes. Raises `WsClosed`."""
    parts = urlsplit(url)
    schemes = ("wss", "ws") if allow_plain else ("wss",)
    try:
        parts.port  # noqa: B018 -- raises on a malformed port
    except ValueError:
        raise WsClosed("bad_url") from None
    if parts.scheme not in schemes or not parts.hostname:
        raise WsClosed("bad_url")
    host = parts.hostname
    default_port = 443 if parts.scheme == "wss" else 80
    port = parts.port or default_port
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except TimeoutError:
        raise WsClosed("timeout") from None
    except OSError:
        raise WsClosed("network") from None
    try:
        if parts.scheme == "wss":
            context = ssl_context or ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=host)
        ws = WSConnection(ConnectionType.CLIENT)
        sock.settimeout(timeout)
        sock.sendall(
            ws.send(Request(host=host if port == default_port else f"{host}:{port}", target=target))
        )
        deadline = monotonic() + timeout
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise WsClosed("timeout")
            # The handshake deadline bounds the whole exchange, not each recv.
            sock.settimeout(max(0.1, remaining))
            data = sock.recv(_RECV_BYTES)
            if not data:
                raise WsClosed("network")
            ws.receive_data(data)
            for event in ws.events():
                if isinstance(event, AcceptConnection):
                    # Frames that arrived in the same read as the 101 stay
                    # buffered in `ws`; the first `recv()` drains them, so a
                    # data frame (even an oversized one) never fails the
                    # handshake itself.
                    return WsConnection(sock, ws, monotonic=monotonic)
                if isinstance(event, RejectConnection):
                    code = "auth_failed" if event.status_code in (401, 403) else "handshake_refused"
                    raise WsClosed(code)
    except WsClosed:
        sock.close()
        raise
    except TimeoutError:
        sock.close()
        raise WsClosed("timeout") from None
    except ssl.SSLCertVerificationError:
        sock.close()
        raise WsClosed("tls_failed") from None
    except (OSError, ProtocolError):
        sock.close()
        raise WsClosed("network") from None

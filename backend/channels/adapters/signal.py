"""The Signal adapter (Phase 16 D5, ADR-020 decision 6): a local daemon.

Friday never talks to Signal's servers and holds no Signal key. The owner
runs `signal-cli` as a linked secondary device of Friday's own Signal
account (a second number: the owner's own devices reach a linked device only
as sync messages, which are dropped) in its own compose sidecar
(profile `signal`, off by default) as `daemon --http --receive-mode manual`;
this adapter dials that daemon's JSON-RPC endpoint (`POST /api/v1/rpc`).

**Polling, not the SSE stream.** In `manual` receive mode the daemon fetches
from Signal only when asked: `poll_once(account)` calls the JSON-RPC
`receive` method with a short server-side wait (`RECEIVE_TIMEOUT_SECONDS`),
exactly like Telegram's `getUpdates`, so Signal fits the existing
`run_channels` poll loop (one advisory lock per account, the same backoff,
`last_ok_at` for `channels_poll`) with no session thread and no long-lived
socket. The `/api/v1/events` SSE stream would need a streaming session and
pushes messages whether or not Friday is listening (lost while the poller
is down); `receive` leaves them queued at Signal until Friday asks.
Residual: signal-cli acknowledges messages to Signal when `receive`
returns them and there is no cursor to rewind, so a process crash between
that response and the last `accept_envelope` loses the not-yet-stored
messages of that one batch -- at most `RECEIVE_MAX_MESSAGES` (10). Each
envelope is stored the moment it is parsed, and a failure storing one
envelope (logged as a closed code) never costs the rest of the batch.

- **The daemon host is fixed (SSRF guard).** `SIGNAL_CLI_URL` must be
  `http://` on loopback (`127.0.0.1`, `::1`, `localhost`) or the compose
  service name `signal-cli`, with no credentials, path, query or fragment;
  anything else is the closed code `daemon_url_refused` and nothing is sent.
  Empty (the default) is `not_configured`. Redirects are never followed and
  proxy env vars are ignored.
- **Direct text messages only.** Group messages, sync messages (the owner's
  own other devices), receipts, typing indicators, reactions, remote
  deletes, stories, edits and calls are dropped before the envelope.
- **No phone number is ever stored.** `external_id` is the sender's ACI
  UUID (`sourceUuid` / `sourceServiceId`), never `sourceNumber`; an envelope
  without one is dropped. The dedupe key is `<uuid>:<timestamp>`. A profile
  name that looks like a phone number is not used as the display label.
  Friday's own number (`SIGNAL_ACCOUNT`) goes only into the JSON-RPC
  params, never into an exception, audit row or log line.
- Replies go through `send` (JSON-RPC `send`, recipient = the peer's UUID
  only), chunked at `SIGNAL_MESSAGE_LIMIT`. A chunk counts as sent only
  when the daemon's per-recipient `results` all say `SUCCESS`
  (`UNREGISTERED_FAILURE`, an identity failure, ... -> `refused`). As with
  Telegram, Discord and Slack, the first failing chunk ends the send
  (`SendFailed`); the pipeline audits it and never retries the reply, so
  chunks already delivered are never sent twice -- the peer may see a
  truncated reply, and the `channel.reply` audit row says it failed.

Failures are closed codes (`SignalError.code` / `SendFailed.code`), never
daemon text. Tests pass an `httpx.MockTransport` (a fake daemon); under the
test settings an adapter without one gets the shared refusing transport
(`channels.adapters.network.default_transport`).
"""

import ipaddress
import itertools
import logging
import re
import uuid
from urllib.parse import urlsplit

import httpx
from django.conf import settings

from channels.adapters.base import ChannelAdapter, ChannelError, SendFailed
from channels.adapters.network import default_transport
from channels.envelope import Envelope
from core.channels import CHANNEL_SIGNAL

logger = logging.getLogger(__name__)

# The only hosts the daemon may live on: loopback, or the compose sidecar.
ALLOWED_DAEMON_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "signal-cli"})
DEFAULT_DAEMON_PORT = 8080
RPC_PATH = "/api/v1/rpc"
# A reply is cut into pieces of at most this many characters (Signal itself
# accepts longer bodies, but turns them into attachments past ~2 000).
SIGNAL_MESSAGE_LIMIT = 2000
# The daemon waits up to this long for a message before `receive` returns
# empty; the HTTP read timeout leaves room for it. Short, because the
# runner polls accounts one after another.
RECEIVE_TIMEOUT_SECONDS = 10
# Small, because a crash after `receive` loses the unstored rest of a batch.
RECEIVE_MAX_MESSAGES = 10
_RECEIVE_HTTP_TIMEOUT = httpx.Timeout(10.0, read=RECEIVE_TIMEOUT_SECONDS + 10.0)
_CALL_HTTP_TIMEOUT = httpx.Timeout(10.0)
EMPTY_REPLY = "(empty reply)"
# A display label that looks like a phone number is dropped.
_PHONE_LIKE = re.compile(r"\+?\d[\d\s().\-/]{4,}\d")
# JSON-RPC 2.0 standard error codes -> closed tokens.
_RPC_CODES = {-32700: "bad_request", -32600: "bad_request", -32601: "unsupported"}


class SignalError(ChannelError):
    """A daemon call failed. `code` is a closed token, never daemon text:
    `not_configured` (no SIGNAL_CLI_URL), `daemon_url_refused` (a host other
    than loopback / `signal-cli`), `account_missing` (no SIGNAL_ACCOUNT),
    `unsupported` (the daemon is not in manual receive mode), `bad_request`,
    `refused`, `timeout`, `network`, `bad_response`."""


def daemon_endpoint():
    """The JSON-RPC URL built from `SIGNAL_CLI_URL`, or `SignalError`.
    Only the scheme, an allowed host and a port survive: the URL is rebuilt,
    never passed through."""
    raw = (getattr(settings, "SIGNAL_CLI_URL", "") or "").strip()
    if not raw:
        raise SignalError("not_configured")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise SignalError("daemon_url_refused") from None
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "http"
        or host not in ALLOWED_DAEMON_HOSTS
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise SignalError("daemon_url_refused")
    if ":" in host:
        host = f"[{ipaddress.ip_address(host)}]"
    return f"http://{host}:{port or DEFAULT_DAEMON_PORT}{RPC_PATH}"


def signal_account():
    """Friday's linked Signal number (`SIGNAL_ACCOUNT`): the daemon
    serves several accounts, every call names one. Never logged."""
    value = (getattr(settings, "SIGNAL_ACCOUNT", "") or "").strip()
    if not value:
        raise SignalError("account_missing")
    return value


def config_problem():
    """None when the adapter is configured, else the closed code (for
    preflight's `channels_accounts`); contacts nothing."""
    try:
        daemon_endpoint()
        signal_account()
    except SignalError as exc:
        return exc.code
    return None


def _aci(value):
    """The canonical lowercase UUID string of an ACI service id, or None
    (a phone number, a `PNI:` id, anything else)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return None
    canonical = str(parsed)
    return canonical if canonical == value.lower() else None


def _display(value):
    if not isinstance(value, str) or _PHONE_LIKE.search(value):
        return ""
    return value


# Envelope parts that mean "not a direct text message from someone else".
_NON_DATA_PARTS = (
    "syncMessage",
    "receiptMessage",
    "typingMessage",
    "callMessage",
    "storyMessage",
    "editMessage",
)
# dataMessage parts that mean "not a plain text message".
_NON_TEXT_DATA = ("groupInfo", "groupV2", "reaction", "remoteDelete", "storyContext")


def normalize_envelope(item):
    """One `receive` result item -> an `Envelope`, or None when it is not a
    direct text message with a UUID sender (dropped before anything is
    stored)."""
    if not isinstance(item, dict):
        return None
    env = item.get("envelope")
    if not isinstance(env, dict):
        return None
    if any(env.get(part) is not None for part in _NON_DATA_PARTS):
        return None
    data = env.get("dataMessage")
    if not isinstance(data, dict):
        return None
    if any(data.get(part) is not None for part in _NON_TEXT_DATA):
        return None
    text = data.get("message")
    if not isinstance(text, str) or not text.strip():
        return None  # an attachment, sticker, etc. with no text
    sender = _aci(env.get("sourceUuid")) or _aci(env.get("sourceServiceId"))
    if sender is None:
        return None  # never fall back to the phone number
    timestamp = env.get("timestamp")
    if not isinstance(timestamp, int) or isinstance(timestamp, bool) or timestamp <= 0:
        return None
    return Envelope(
        external_id=sender,
        text=text,
        message_id=f"{sender}:{timestamp}",
        is_direct=True,
        display=_display(env.get("sourceName")),
    )


def chunks(text):
    """`text` cut into Signal-sized pieces; never an empty message."""
    text = text or EMPTY_REPLY
    return [
        text[start : start + SIGNAL_MESSAGE_LIMIT]
        for start in range(0, len(text), SIGNAL_MESSAGE_LIMIT)
    ]


def _check_send_result(result):
    """signal-cli's `send` result carries one entry per recipient in
    `results`; anything but `SUCCESS` (e.g. `UNREGISTERED_FAILURE`,
    `IDENTITY_FAILURE`, `NETWORK_FAILURE`) is `refused`. Only the `type`
    is read -- never the recipient address (it may hold a number)."""
    if not isinstance(result, dict) or "results" not in result:
        return
    results = result["results"]
    if not isinstance(results, list) or not results:
        raise SignalError("refused")
    for entry in results:
        if not isinstance(entry, dict) or entry.get("type") != "SUCCESS":
            raise SignalError("refused")


class SignalAdapter(ChannelAdapter):
    kind = CHANNEL_SIGNAL
    pollable = True

    def __init__(self, *, transport=None):
        # Injectable for tests (a fake daemon); None = the daemon.
        self._transport = transport
        self._ids = itertools.count(1)

    def _rpc(self, method, params, *, timeout=_CALL_HTTP_TIMEOUT):
        endpoint = daemon_endpoint()
        payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": next(self._ids)}
        transport = self._transport if self._transport is not None else default_transport()
        try:
            with httpx.Client(
                transport=transport, timeout=timeout, follow_redirects=False, trust_env=False
            ) as client:
                response = client.post(endpoint, json=payload)
        except httpx.TimeoutException:
            raise SignalError("timeout") from None
        except httpx.HTTPError:
            raise SignalError("network") from None
        if response.status_code != 200:
            raise SignalError("refused")
        try:
            body = response.json()
        except ValueError:
            raise SignalError("bad_response") from None
        if not isinstance(body, dict):
            raise SignalError("bad_response")
        error = body.get("error")
        if error is not None:
            code = error.get("code") if isinstance(error, dict) else None
            raise SignalError(_RPC_CODES.get(code, "refused"))
        if "result" not in body:
            raise SignalError("bad_response")
        return body["result"]

    def send(self, account, external_id, text):
        recipient = _aci(external_id)
        if recipient is None:
            # Only a paired UUID is ever a recipient (never a number).
            raise SendFailed("bad_recipient")
        try:
            number = signal_account()
            for piece in chunks(text):
                result = self._rpc(
                    "send", {"account": number, "recipient": [recipient], "message": piece}
                )
                _check_send_result(result)
        except SignalError as exc:
            raise SendFailed(exc.code) from None

    def receive(self):
        result = self._rpc(
            "receive",
            {
                "account": signal_account(),
                "timeout": RECEIVE_TIMEOUT_SECONDS,
                "maxMessages": RECEIVE_MAX_MESSAGES,
            },
            timeout=_RECEIVE_HTTP_TIMEOUT,
        )
        if not isinstance(result, list):
            raise SignalError("bad_response")
        return result

    def poll_once(self, account):
        """One `receive` for `account`; each direct text message is stored
        and enqueued (`accept_envelope`, its own committed transaction).
        Returns the number of items received. Raises `SignalError`; the
        runner records its code."""
        from channels.ingest import EnvelopeRefused, accept_envelope

        items = self.receive()
        for item in items:
            # One bad envelope never costs the rest of the batch: the daemon
            # already acknowledged all of them to Signal.
            try:
                envelope = normalize_envelope(item)
                if envelope is None:
                    continue
                accept_envelope(account, envelope)
            except EnvelopeRefused:
                logger.warning("signal message refused: kind=%s", self.kind)
            except Exception as exc:  # noqa: BLE001 -- keep the batch going
                # The class name only: an exception's text could carry
                # message text or a number.
                logger.error(
                    "signal message not stored: kind=%s error=internal_error class=%s",
                    self.kind,
                    type(exc).__name__,
                )
        return len(items)

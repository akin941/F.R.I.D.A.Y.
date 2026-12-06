"""The Discord adapter (Phase 16 D4, ADR-020 decision 6): the gateway.

A streaming adapter: `run_session(account, session)` dials out to the
Discord gateway (`wss://gateway.discord.gg`, API v10, JSON encoding) over
`channels.adapters.wsclient`, identifies with the intents
`DIRECT_MESSAGES` and `MESSAGE_CONTENT` only, heartbeats at the interval
the gateway's Hello names, and resumes (`session_id` + last sequence) on a
reconnect when the gateway allows it. The runner (`channels.runner`) holds
the account's advisory lock for the whole session and reconnects with a
capped backoff. Nothing listens; no `discord.py`.

- **DMs only.** A `MESSAGE_CREATE` with a `guild_id`, from a bot, from a
  webhook, from the bot itself, of a system type or without text is
  dropped *before* the envelope, so no guild text is ever stored. The
  immutable `external_id` is the author's user id; `message_id` the
  message id (the `InboundMessage` dedupe key).
- **The cursor.** The resume sequence advances past a dispatch only after
  `accept_envelope` committed it, so a crash mid-dispatch replays it on
  resume and the dedupe row drops the duplicate.
- **Replies** go over REST: `POST /users/@me/channels` resolves the
  peer's DM channel from its user id (never a channel id taken from a
  message), then `POST /channels/{id}/messages`, chunked at 2000
  characters, with mentions disabled.
- **The token** comes from the vault only (`channel_discord/bot_token`).
  No exception, audit row or log line carries it, a URL or provider text:
  failures are closed codes (`DiscordError.code`, `SendFailed.code`).

Tests inject an `httpx.MockTransport` and a fake `ws_connect`; an adapter
built without them refuses under `CHANNELS_BLOCK_NETWORK` (test settings).
"""

import json
import logging
import random
import time
from urllib.parse import urlsplit

import httpx

from channels.adapters.base import ChannelAdapter, ChannelError, SendFailed
from channels.adapters.network import (
    default_transport,
    default_ws_connect,
    retry_after_seconds,
)
from channels.adapters.vault import vault_secret
from channels.adapters.wsclient import WsClosed
from channels.envelope import Envelope
from core.channels import CHANNEL_DISCORD

logger = logging.getLogger(__name__)

API_BASE = "https://discord.com/api/v10"
GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
_GATEWAY_QUERY = "v=10&encoding=json"
# Only a resume URL on this domain is followed (the governance twin's hosts).
GATEWAY_HOST_SUFFIX = ".discord.gg"
# Discord's documented per-message character limit.
DISCORD_MESSAGE_LIMIT = 2000
INTENT_DIRECT_MESSAGES = 1 << 12
INTENT_MESSAGE_CONTENT = 1 << 15
INTENTS = INTENT_DIRECT_MESSAGES | INTENT_MESSAGE_CONTENT
# Message types that carry a person's text: DEFAULT and REPLY.
_TEXT_MESSAGE_TYPES = (0, 19)
HELLO_TIMEOUT_SECONDS = 30.0
RECV_SLICE_SECONDS = 1.0
EMPTY_REPLY = "(empty reply)"
USER_AGENT = "DiscordBot (https://github.com, 1)"
_HTTP_TIMEOUT = httpx.Timeout(10.0)

OP_DISPATCH = 0
OP_HEARTBEAT = 1
OP_IDENTIFY = 2
OP_RESUME = 6
OP_RECONNECT = 7
OP_INVALID_SESSION = 9
OP_HELLO = 10
OP_HEARTBEAT_ACK = 11

# Gateway close codes -> closed codes. Codes after which a resume is
# impossible drop the session state.
_CLOSE_CODES = {
    4004: "auth_failed",
    4010: "refused",
    4011: "refused",
    4012: "refused",
    4013: "intents_invalid",
    4014: "intents_disallowed",
    4007: "session_expired",
    4009: "session_expired",
}
_NO_RESUME_CLOSE_CODES = frozenset({4004, 4007, 4009, 4010, 4011, 4012, 4013, 4014})


class DiscordError(ChannelError):
    """A gateway or REST failure. `code` is closed: `credential_missing`,
    `credential_unreadable`, `auth_failed`, `intents_disallowed`,
    `intents_invalid`, `session_expired`, `invalid_session`,
    `heartbeat_timeout`, `rate_limited`, `timeout`, `network`, `closed`,
    `protocol_error`, `bad_response`, `refused`."""


def bot_token(account):
    try:
        return vault_secret(account, "bot_token")
    except ChannelError as exc:
        raise DiscordError(exc.code) from None


def normalize_message(data, bot_user_id=None):
    """One `MESSAGE_CREATE` payload -> an `Envelope`, or None when it is not
    a person's DM text (dropped before anything is stored)."""
    if not isinstance(data, dict):
        return None
    if data.get("guild_id") is not None or data.get("webhook_id") is not None:
        return None
    if data.get("type", 0) not in _TEXT_MESSAGE_TYPES:
        return None
    author = data.get("author")
    if not isinstance(author, dict) or author.get("bot") or author.get("system"):
        return None
    author_id = author.get("id")
    message_id = data.get("id")
    if not isinstance(author_id, str) or not author_id.isdigit():
        return None
    if bot_user_id is not None and author_id == bot_user_id:
        return None
    if not isinstance(message_id, str) or not message_id.isdigit():
        return None
    text = data.get("content")
    if not isinstance(text, str) or not text.strip():
        return None  # an attachment or sticker without text: nothing to relay
    display = author.get("global_name") or author.get("username") or ""
    return Envelope(
        external_id=author_id,
        text=text,
        message_id=message_id,
        is_direct=True,
        display=display if isinstance(display, str) else "",
    )


def chunks(text):
    text = text or EMPTY_REPLY
    return [
        text[start : start + DISCORD_MESSAGE_LIMIT]
        for start in range(0, len(text), DISCORD_MESSAGE_LIMIT)
    ]


def _code_for_status(status):
    if status == 401:
        return "auth_failed"
    if status == 429:
        return "rate_limited"
    return "refused"


def _resume_url(url):
    """The READY `resume_gateway_url`, followed only on the gateway domain."""
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "wss" or not (
        host == "gateway.discord.gg" or host.endswith(GATEWAY_HOST_SUFFIX)
    ):
        return None
    return f"wss://{host}/?{_GATEWAY_QUERY}"


class _Resume:
    """What a resume needs; held in memory only (one process holds the
    account's lock), never stored."""

    def __init__(self):
        self.session_id = None
        self.seq = None
        self.url = None
        self.bot_user_id = None

    def clear(self):
        self.session_id = None
        self.seq = None
        self.url = None


class DiscordAdapter(ChannelAdapter):
    kind = CHANNEL_DISCORD
    streaming = True

    def __init__(
        self,
        *,
        transport=None,
        ws_connect=None,
        monotonic=time.monotonic,
        rng=None,
        sleep=time.sleep,
    ):
        # Injectable for tests; None = the network.
        self._transport = transport
        self._sleep = sleep
        self._ws_connect = ws_connect
        self._monotonic = monotonic
        self._rng = rng or random.random
        self._resume = {}  # account id -> _Resume
        self._dm_channels = {}  # (account id, user id) -> DM channel id

    # --- REST ---

    def _post(self, token, path, payload):
        headers = {"Authorization": f"Bot {token}", "User-Agent": USER_AGENT}
        try:
            transport = self._transport if self._transport is not None else default_transport()
            with httpx.Client(transport=transport, timeout=_HTTP_TIMEOUT) as client:
                return client.post(f"{API_BASE}{path}", json=payload, headers=headers)
        except httpx.TimeoutException:
            raise DiscordError("timeout") from None
        except httpx.HTTPError:
            raise DiscordError("network") from None

    def _rest(self, token, path, payload):
        response = self._post(token, path, payload)
        if response.status_code == 429:
            # Rate limited: wait the advertised time once (capped) and retry
            # once, so a reply is not lost to a short bucket reset.
            self._sleep(retry_after_seconds(response))
            response = self._post(token, path, payload)
        if response.status_code not in (200, 201):
            raise DiscordError(_code_for_status(response.status_code))
        try:
            body = response.json()
        except ValueError:
            raise DiscordError("bad_response") from None
        if not isinstance(body, dict):
            raise DiscordError("bad_response")
        return body

    def _dm_channel(self, account, token, user_id):
        key = (account.pk, user_id)
        channel_id = self._dm_channels.get(key)
        if channel_id is None:
            body = self._rest(token, "/users/@me/channels", {"recipient_id": user_id})
            channel_id = body.get("id")
            if not isinstance(channel_id, str) or not channel_id.isdigit():
                raise DiscordError("bad_response")
            self._dm_channels[key] = channel_id
        return channel_id

    def send(self, account, external_id, text):
        try:
            if not isinstance(external_id, str) or not external_id.isdigit():
                raise DiscordError("refused")
            token = bot_token(account)
            channel_id = self._dm_channel(account, token, external_id)
            for piece in chunks(text):
                try:
                    self._rest(
                        token,
                        f"/channels/{channel_id}/messages",
                        {"content": piece, "allowed_mentions": {"parse": []}},
                    )
                except DiscordError as exc:
                    if exc.code == "refused":
                        # The DM channel may be gone: resolve it afresh next time.
                        self._dm_channels.pop((account.pk, external_id), None)
                    raise
        except DiscordError as exc:
            raise SendFailed(exc.code) from None

    # --- the gateway session ---

    def run_session(self, account, session):
        """One gateway connection for `account`, until `session.stop` is set
        or the connection ends. Returns `reconnect` (resume at once) or
        `stopped`; raises `DiscordError` / `WsClosed` with a closed code."""
        token = bot_token(account)
        state = self._resume.setdefault(account.pk, _Resume())
        url = state.url if state.session_id and state.url else GATEWAY_URL
        try:
            conn = (self._ws_connect or default_ws_connect())(url)
        except WsClosed as exc:
            raise DiscordError(exc.code) from None
        try:
            return self._run(account, session, conn, token, state)
        except WsClosed as exc:
            if exc.close_code in _NO_RESUME_CLOSE_CODES:
                state.clear()
            raise DiscordError(_CLOSE_CODES.get(exc.close_code, exc.code)) from None
        finally:
            conn.close(1000 if session.stop.is_set() else 4000)

    def _send(self, conn, op, data):
        conn.send_text(json.dumps({"op": op, "d": data}, separators=(",", ":")))

    def _hello(self, conn):
        deadline = self._monotonic() + HELLO_TIMEOUT_SECONDS
        while self._monotonic() < deadline:
            frame = _parse(conn.recv(RECV_SLICE_SECONDS))
            if frame is None:
                continue
            if frame.get("op") != OP_HELLO:
                raise DiscordError("protocol_error")
            interval = (frame.get("d") or {}).get("heartbeat_interval")
            if not isinstance(interval, int | float) or interval <= 0:
                raise DiscordError("protocol_error")
            return interval / 1000.0
        raise DiscordError("timeout")

    def _run(self, account, session, conn, token, state):
        interval = self._hello(conn)
        if state.session_id and state.seq is not None:
            self._send(
                conn, OP_RESUME, {"token": token, "session_id": state.session_id, "seq": state.seq}
            )
        else:
            state.clear()
            self._send(
                conn,
                OP_IDENTIFY,
                {
                    "token": token,
                    "intents": INTENTS,
                    "properties": {"os": "linux", "browser": "friday", "device": "friday"},
                },
            )
        next_beat = self._monotonic() + interval * self._rng()
        acked = True
        while not session.stop.is_set():
            now = self._monotonic()
            if now >= next_beat:
                if not acked:
                    # A zombie connection: no ACK for the last heartbeat.
                    raise DiscordError("heartbeat_timeout")
                self._send(conn, OP_HEARTBEAT, state.seq)
                acked = False
                next_beat = now + interval
            frame = _parse(conn.recv(min(RECV_SLICE_SECONDS, max(0.0, next_beat - now))))
            if frame is None:
                continue
            op = frame.get("op")
            if op == OP_DISPATCH:
                self._dispatch(account, session, state, frame)
            elif op == OP_HEARTBEAT:
                self._send(conn, OP_HEARTBEAT, state.seq)
            elif op == OP_HEARTBEAT_ACK:
                acked = True
                session.mark_ok()
            elif op == OP_RECONNECT:
                return "reconnect"
            elif op == OP_INVALID_SESSION:
                if frame.get("d") is not True:
                    state.clear()
                raise DiscordError("invalid_session")
        return "stopped"

    def _dispatch(self, account, session, state, frame):
        from channels.ingest import EnvelopeRefused, accept_envelope

        kind = frame.get("t")
        data = frame.get("d")
        if kind == "READY" and isinstance(data, dict):
            state.session_id = (
                data.get("session_id") if isinstance(data.get("session_id"), str) else None
            )
            state.url = _resume_url(data.get("resume_gateway_url"))
            user = data.get("user")
            if isinstance(user, dict) and isinstance(user.get("id"), str):
                state.bot_user_id = user["id"]
            session.mark_ok()
        elif kind == "RESUMED":
            session.mark_ok()
        elif kind == "MESSAGE_CREATE":
            envelope = normalize_message(data, state.bot_user_id)
            if envelope is not None:
                try:
                    accept_envelope(account, envelope)
                except EnvelopeRefused:
                    logger.warning("discord message refused: kind=%s", self.kind)
        seq = frame.get("s")
        # Advanced only after accept_envelope's transaction committed.
        if isinstance(seq, int) and not isinstance(seq, bool):
            state.seq = seq


def _parse(raw):
    if raw is None:
        return None
    try:
        frame = json.loads(raw)
    except ValueError:
        return None
    return frame if isinstance(frame, dict) else None

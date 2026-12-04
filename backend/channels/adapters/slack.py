"""The Slack adapter (Phase 16 D4, ADR-020 decision 6): Socket Mode.

A streaming adapter: `run_session(account, session)` asks
`apps.connections.open` (the app-level token, `channel_slack/app_token`)
for a one-time `wss://` URL, dials it over `channels.adapters.wsclient` and
reads envelopes until Slack asks for a reconnect (`disconnect`), the
connection drops or `session.stop` is set. The runner (`channels.runner`)
holds the account's advisory lock for the whole session and reconnects
with a capped backoff. Nothing listens: Socket Mode needs no public URL.

- **Ack after commit.** Every envelope is acknowledged by its
  `envelope_id` -- but only after `accept_envelope` committed the message
  (or the envelope was dropped). A crash before the ack makes Slack
  redeliver it; the `InboundMessage` dedupe row drops the copy.
- **IMs only.** Only `events_api` envelopes whose event is a `message` with
  `channel_type` `im`, no `subtype` and no `bot_id` become envelopes; every
  other event (channels, groups, edits, bot posts, slash commands,
  interactivity) is acked and dropped before anything is stored. The
  immutable `external_id` is `team:user`; `message_id` is `channel:ts`
  (unique per message, identical on a redelivery).
- **Liveness.** The client pings every `PING_INTERVAL_SECONDS`; no frame
  (pongs count) for `IDLE_TIMEOUT_SECONDS` ends the session (`timeout`).
- **Replies** go through `conversations.open` (the peer's IM channel,
  resolved from its user id) and `chat.postMessage` with the bot token
  (`channel_slack/bot_token`), chunked at 3500 characters.
- **Secrets.** Both tokens come from the vault only. The Socket Mode URL
  carries a connection ticket and is never logged; Slack's own `error`
  strings are mapped to closed codes, never stored.

Tests inject an `httpx.MockTransport` and a fake `ws_connect`; an adapter
built without them refuses under `CHANNELS_BLOCK_NETWORK` (test settings).
"""

import json
import logging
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
from core.channels import CHANNEL_SLACK

logger = logging.getLogger(__name__)

API_BASE = "https://slack.com/api"
# Only a Socket Mode URL on this domain is dialled (the twin's hosts).
SOCKET_HOST_SUFFIX = ".slack.com"
# Slack accepts ~4000 characters per message; 3500 leaves room for markup.
SLACK_MESSAGE_LIMIT = 3500
PING_INTERVAL_SECONDS = 30.0
IDLE_TIMEOUT_SECONDS = 120.0
RECV_SLICE_SECONDS = 1.0
EMPTY_REPLY = "(empty reply)"
_HTTP_TIMEOUT = httpx.Timeout(10.0)
_AUTH_ERRORS = frozenset(
    {
        "invalid_auth",
        "not_authed",
        "account_inactive",
        "token_revoked",
        "token_expired",
        "not_allowed_token_type",
        "missing_scope",
    }
)


class SlackError(ChannelError):
    """A Web API or Socket Mode failure. `code` is closed:
    `credential_missing`, `credential_unreadable`, `auth_failed`,
    `rate_limited`, `timeout`, `network`, `closed`, `protocol_error`,
    `bad_response`, `refused`."""


def _code_for_error(error):
    if error in _AUTH_ERRORS:
        return "auth_failed"
    if error == "ratelimited":
        return "rate_limited"
    return "refused"


def _socket_url(url):
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "wss" or not host.endswith(SOCKET_HOST_SUFFIX):
        return None
    if port not in (None, 443) or parts.username is not None or "@" in parts.netloc:
        return None
    return url


def normalize_event(payload):
    """One `events_api` payload -> an `Envelope`, or None when it is not a
    person's IM text (dropped before anything is stored)."""
    if not isinstance(payload, dict):
        return None
    event = payload.get("event")
    if not isinstance(event, dict) or event.get("type") != "message":
        return None
    if event.get("channel_type") != "im":
        return None
    if "subtype" in event or event.get("bot_id") or event.get("bot_profile"):
        return None
    team = payload.get("team_id") or event.get("team")
    user = event.get("user")
    channel = event.get("channel")
    ts = event.get("ts")
    if not all(isinstance(v, str) and v for v in (team, user, channel, ts)):
        return None
    text = event.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    return Envelope(
        external_id=f"{team}:{user}",
        text=text,
        message_id=f"{channel}:{ts}",
        is_direct=True,
    )


def chunks(text):
    text = text or EMPTY_REPLY
    return [
        text[start : start + SLACK_MESSAGE_LIMIT]
        for start in range(0, len(text), SLACK_MESSAGE_LIMIT)
    ]


def _token(account, name):
    try:
        return vault_secret(account, name)
    except ChannelError as exc:
        raise SlackError(exc.code) from None


class SlackAdapter(ChannelAdapter):
    kind = CHANNEL_SLACK
    streaming = True

    def __init__(
        self, *, transport=None, ws_connect=None, monotonic=time.monotonic, sleep=time.sleep
    ):
        self._sleep = sleep
        # Injectable for tests; None = the network (or the test-settings block).
        self._transport = transport
        self._ws_connect = ws_connect
        self._monotonic = monotonic
        self._im_channels = {}  # (account id, user id) -> IM channel id

    # --- Web API ---

    def _post(self, token, method, payload):
        transport = self._transport if self._transport is not None else default_transport()
        try:
            with httpx.Client(transport=transport, timeout=_HTTP_TIMEOUT) as client:
                return client.post(
                    f"{API_BASE}/{method}",
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.TimeoutException:
            raise SlackError("timeout") from None
        except httpx.HTTPError:
            raise SlackError("network") from None

    def _api(self, token, method, payload):
        response = self._post(token, method, payload)
        if response.status_code == 429:
            # Rate limited: wait the advertised time once (capped) and retry
            # once, so a reply is not lost to a short window.
            self._sleep(retry_after_seconds(response))
            response = self._post(token, method, payload)
        if response.status_code == 429:
            raise SlackError("rate_limited")
        if response.status_code != 200:
            raise SlackError("refused")
        try:
            body = response.json()
        except ValueError:
            raise SlackError("bad_response") from None
        if not isinstance(body, dict):
            raise SlackError("bad_response")
        if body.get("ok") is not True:
            raise SlackError(_code_for_error(body.get("error")))
        return body

    def _im_channel(self, account, token, user):
        key = (account.pk, user)
        channel = self._im_channels.get(key)
        if channel is None:
            body = self._api(token, "conversations.open", {"users": user})
            channel = (body.get("channel") or {}).get("id")
            if not isinstance(channel, str) or not channel:
                raise SlackError("bad_response")
            self._im_channels[key] = channel
        return channel

    def send(self, account, external_id, text):
        try:
            team, _, user = (external_id or "").partition(":")
            if not team or not user:
                raise SlackError("refused")
            token = _token(account, "bot_token")
            channel = self._im_channel(account, token, user)
            for piece in chunks(text):
                try:
                    self._api(token, "chat.postMessage", {"channel": channel, "text": piece})
                except SlackError as exc:
                    if exc.code == "refused":
                        # The IM may be gone (channel_not_found, ...): resolve
                        # it afresh next time.
                        self._im_channels.pop((account.pk, user), None)
                    raise
        except SlackError as exc:
            raise SendFailed(exc.code) from None

    # --- the Socket Mode session ---

    def open_connection(self, account):
        body = self._api(_token(account, "app_token"), "apps.connections.open", {})
        url = _socket_url(body.get("url"))
        if url is None:
            raise SlackError("bad_response")
        return url

    def run_session(self, account, session):
        """One Socket Mode connection for `account`. Returns `reconnect`
        (Slack asked for one) or `stopped`; raises `SlackError`."""
        url = self.open_connection(account)
        try:
            conn = (self._ws_connect or default_ws_connect())(url)
        except WsClosed as exc:
            raise SlackError(exc.code) from None
        try:
            return self._run(account, session, conn)
        except WsClosed as exc:
            raise SlackError(exc.code) from None
        finally:
            conn.close(1000)

    def _run(self, account, session, conn):
        next_ping = self._monotonic() + PING_INTERVAL_SECONDS
        while not session.stop.is_set():
            now = self._monotonic()
            if now - conn.last_activity > IDLE_TIMEOUT_SECONDS:
                raise SlackError("timeout")
            if now >= next_ping:
                conn.ping()
                next_ping = now + PING_INTERVAL_SECONDS
            raw = conn.recv(RECV_SLICE_SECONDS)
            if raw is None:
                continue
            try:
                frame = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            kind = frame.get("type")
            if kind == "hello":
                session.mark_ok()
                continue
            if kind == "disconnect":
                return "reconnect"
            envelope_id = frame.get("envelope_id")
            if not isinstance(envelope_id, str) or not envelope_id:
                continue
            if kind == "events_api":
                self._accept(account, frame.get("payload"))
            # Acked only after accept_envelope committed (or the event was
            # dropped): an unacked envelope is redelivered by Slack.
            conn.send_text(json.dumps({"envelope_id": envelope_id}))
            session.mark_ok()
        return "stopped"

    def _accept(self, account, payload):
        from channels.ingest import EnvelopeRefused, accept_envelope

        envelope = normalize_event(payload)
        if envelope is None:
            return
        try:
            accept_envelope(account, envelope)
        except EnvelopeRefused:
            logger.warning("slack message refused: kind=%s", self.kind)

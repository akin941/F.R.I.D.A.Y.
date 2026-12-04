"""The Telegram adapter (Phase 16 D3, ADR-020 decision 6): long polling.

`TelegramAdapter.poll_once(account)` dials out to the Bot API's
`getUpdates` (a 25-second long poll, `offset` from `ChannelAccount.state`),
normalises each private-chat text message to an `Envelope`, hands it to
`channels.ingest.accept_envelope` and only then advances the cursor -- so a
crash between the two redelivers the update, and the `InboundMessage`
dedupe row drops it. Nothing here listens; nothing here runs the LLM.

- Private chats only: anything else (groups, channels, edited messages,
  callback queries) is dropped *before* the envelope, so no group text is
  ever stored. The immutable `external_id` is the chat id.
- The token comes from the credential vault (`channel_telegram/bot_token`),
  falling back to the `TELEGRAM_BOT_TOKEN` env var (D1). It sits in the
  request URL (the Bot API's design), so no exception, audit row or log line
  here ever carries a URL, an httpx error text or provider text: failures
  are closed codes (`TelegramError.code` / `SendFailed.code`). The `httpx`
  logger is held at WARNING (settings.LOGGING) for the same reason.
- Replies go through `send`, chunked at Telegram's 4096-character limit.

Tests pass an `httpx.MockTransport`; no test reaches the network.
"""

import logging

import httpx
from django.conf import settings
from django.utils import timezone

from channels.adapters.base import ChannelAdapter, SendFailed
from channels.envelope import Envelope
from channels.kinds import ENV_FALLBACK, VAULT_CONNECTOR
from core.channels import CHANNEL_TELEGRAM

logger = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
# Telegram's own documented per-message character limit for sendMessage.
TELEGRAM_MESSAGE_LIMIT = 4096
# The long poll's server-side wait (D3); the read timeout leaves room for it.
POLL_TIMEOUT_SECONDS = 25
_POLL_HTTP_TIMEOUT = httpx.Timeout(10.0, read=POLL_TIMEOUT_SECONDS + 10.0)
_CALL_HTTP_TIMEOUT = httpx.Timeout(10.0)
# getUpdates returns at most this many updates per call (Bot API max 100).
POLL_LIMIT = 50
STATE_OFFSET_KEY = "telegram_offset"
EMPTY_REPLY = "(empty reply)"


class TelegramError(Exception):
    """A Bot API call failed. `code` is a closed token, never provider text:
    `credential_missing`, `credential_unreadable`, `auth_failed`,
    `conflict` (a webhook is set, or another poller holds the bot),
    `rate_limited`, `timeout`, `network`, `bad_response`, `refused`."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _code_for_status(status):
    if status in (401, 403, 404):
        return "auth_failed"
    if status == 409:
        return "conflict"
    if status == 429:
        return "rate_limited"
    return "refused"


def bot_token(account):
    """The account's bot token: the vault first, then the env fallback.
    Raises `TelegramError` with a closed code; the value is never logged."""
    from connectors.credentials import CredentialUnavailable, credential_value

    try:
        _kind, value = credential_value(
            account.workspace, VAULT_CONNECTOR[CHANNEL_TELEGRAM], "bot_token"
        )
    except CredentialUnavailable as exc:
        fallback = getattr(settings, ENV_FALLBACK[CHANNEL_TELEGRAM]["bot_token"], "")
        if fallback:
            return fallback
        raise TelegramError(exc.code) from None
    if not value:
        # An empty vault value counts as missing: the env fallback applies.
        fallback = getattr(settings, ENV_FALLBACK[CHANNEL_TELEGRAM]["bot_token"], "")
        if fallback:
            return fallback
        raise TelegramError("credential_missing")
    return value


def has_token(account):
    """True when `account` has a usable bot token (vault or env); never
    returns or logs the value."""
    try:
        return bool(bot_token(account))
    except TelegramError:
        return False


def _blocked_transport(request):
    return httpx.Response(503)


def default_transport():
    """None (the network) in a deployment. Under the test settings
    (`CHANNELS_BLOCK_NETWORK`), every adapter built without a transport
    gets a refusing mock instead: no test can reach api.telegram.org."""
    if getattr(settings, "CHANNELS_BLOCK_NETWORK", False):
        return httpx.MockTransport(_blocked_transport)
    return None


def normalize_update(update):
    """One Telegram `Update` -> an `Envelope`, or None when it is not a
    private-chat text message (dropped before anything is stored)."""
    if not isinstance(update, dict):
        return None
    update_id = update.get("update_id")
    message = update.get("message")
    if not isinstance(update_id, int) or not isinstance(message, dict):
        return None
    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("type") != "private":
        return None
    chat_id = chat.get("id")
    if not isinstance(chat_id, int) or isinstance(chat_id, bool):
        return None
    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return None  # a sticker/photo/etc. with no caption: nothing to relay
    sender = message.get("from") if isinstance(message.get("from"), dict) else {}
    display = " ".join(
        part
        for part in (sender.get("first_name"), sender.get("last_name"))
        if isinstance(part, str) and part
    )
    if not display and isinstance(sender.get("username"), str):
        display = sender["username"]
    return Envelope(
        external_id=str(chat_id),
        text=text,
        # update_id is unique per bot and identical in poll and webhook mode.
        message_id=str(update_id),
        is_direct=True,
        display=display,
    )


def chunks(text):
    """`text` cut into Telegram-sized pieces; never an empty message."""
    text = text or EMPTY_REPLY
    return [
        text[start : start + TELEGRAM_MESSAGE_LIMIT]
        for start in range(0, len(text), TELEGRAM_MESSAGE_LIMIT)
    ]


class TelegramAdapter(ChannelAdapter):
    kind = CHANNEL_TELEGRAM
    pollable = True

    def __init__(self, *, transport=None):
        # Injectable for tests (`httpx.MockTransport`); None = the network.
        self._transport = transport
        # Accounts whose webhook was already deleted by this process.
        self._webhook_cleared = set()

    # --- Bot API calls ---

    def _call(self, token, method, payload, *, timeout=_CALL_HTTP_TIMEOUT):
        try:
            transport = self._transport if self._transport is not None else default_transport()
            with httpx.Client(transport=transport, timeout=timeout) as client:
                response = client.post(f"{API_BASE}/bot{token}/{method}", json=payload)
        except httpx.TimeoutException:
            raise TelegramError("timeout") from None
        except httpx.HTTPError:
            raise TelegramError("network") from None
        if response.status_code != 200:
            raise TelegramError(_code_for_status(response.status_code))
        try:
            body = response.json()
        except ValueError:
            raise TelegramError("bad_response") from None
        if not isinstance(body, dict) or body.get("ok") is not True:
            code = body.get("error_code") if isinstance(body, dict) else None
            raise TelegramError(_code_for_status(code) if isinstance(code, int) else "refused")
        return body.get("result")

    def send(self, account, external_id, text):
        try:
            token = bot_token(account)
            for piece in chunks(text):
                self._call(token, "sendMessage", {"chat_id": external_id, "text": piece})
        except TelegramError as exc:
            raise SendFailed(exc.code) from None

    def delete_webhook(self, account):
        """Poll mode only: getUpdates is refused (409) while a webhook is
        set, so the adapter drops it once per account per process."""
        if account.pk in self._webhook_cleared:
            return
        self._call(bot_token(account), "deleteWebhook", {"drop_pending_updates": False})
        self._webhook_cleared.add(account.pk)

    def get_updates(self, account, offset):
        payload = {
            "timeout": POLL_TIMEOUT_SECONDS,
            "limit": POLL_LIMIT,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = offset
        result = self._call(bot_token(account), "getUpdates", payload, timeout=_POLL_HTTP_TIMEOUT)
        if not isinstance(result, list):
            raise TelegramError("bad_response")
        return result

    # --- the poll ---

    def poll_once(self, account):
        """One long poll for `account`. Each usable update is stored and
        enqueued (`accept_envelope`, its own committed transaction) before
        the cursor moves past it. Returns the number of updates consumed.
        Raises `TelegramError`; the runner records its code."""
        from channels.ingest import EnvelopeRefused, accept_envelope
        from channels.models import ChannelAccount

        self.delete_webhook(account)
        offset = (account.state or {}).get(STATE_OFFSET_KEY)
        if not isinstance(offset, int):
            offset = None
        try:
            updates = self.get_updates(account, offset)
        except TelegramError as exc:
            if exc.code == "conflict":
                # A webhook was (re)set since we deleted it, or another
                # poller holds the bot: delete the webhook again next time.
                self._webhook_cleared.discard(account.pk)
            raise
        consumed = 0
        for update in sorted(
            (u for u in updates if isinstance(u, dict) and isinstance(u.get("update_id"), int)),
            key=lambda u: u["update_id"],
        ):
            envelope = normalize_update(update)
            if envelope is not None:
                try:
                    accept_envelope(account, envelope)
                except EnvelopeRefused:
                    logger.warning("telegram update refused: kind=%s", self.kind)
            # Advanced only after accept_envelope's transaction committed.
            state = dict(account.state or {})
            state[STATE_OFFSET_KEY] = update["update_id"] + 1
            account.state = state
            ChannelAccount.objects.filter(pk=account.pk).update(
                state=state, updated_at=timezone.now()
            )
            consumed += 1
        return consumed

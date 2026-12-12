"""Telegram Bot API calls `integrations` still makes itself (MVP 9 §4):
only `setWebhook`, for `manage.py register_telegram_webhook` in
`TELEGRAM_MODE=webhook`. Every other call -- getUpdates, deleteWebhook,
sendMessage with its 4096-character chunking -- lives in the `channels`
Telegram adapter (Phase 16 D3). Tests substitute `_post`; CI never calls
the real Bot API.
"""

import json
import urllib.request

from django.conf import settings

# urlopen's default timeout is unbounded -- a stalled Telegram API call
# would otherwise hang the register_telegram_webhook command indefinitely
# (Codex review, branch 3 round 4).
_REQUEST_TIMEOUT_SECONDS = 10


def _api_url(method):
    return f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}"


def _post(method, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(_api_url(method), data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read())


def set_webhook(webhook_url, secret_token):
    return _post("setWebhook", {"url": webhook_url, "secret_token": secret_token})

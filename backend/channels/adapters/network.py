"""The network seams of the streaming adapters (Phase 16 D4).

In a deployment, `default_transport()` is None (httpx dials the provider)
and `default_ws_connect()` is `wsclient.connect`. Under the test settings
(`CHANNELS_BLOCK_NETWORK`, the Telegram adapter's pattern), an adapter built
without its own transport or connector gets a refusing mock instead (an HTTP
503 / a `WsClosed("refused")`), so no test can reach discord.com,
gateway.discord.gg, slack.com or wss-primary.slack.com.
"""

import httpx
from django.conf import settings

from channels.adapters.wsclient import WsClosed, connect


def _blocked(request):
    return httpx.Response(503)


def _blocked_connect(url, **kwargs):
    raise WsClosed("refused")


def network_blocked():
    return bool(getattr(settings, "CHANNELS_BLOCK_NETWORK", False))


def default_transport():
    return httpx.MockTransport(_blocked) if network_blocked() else None


# A 429's `Retry-After` is honoured once, up to this long (a reply runs in
# a Celery task; it must not sleep for minutes).
RETRY_AFTER_CAP_SECONDS = 5.0


def retry_after_seconds(response):
    """The 429 response's `Retry-After` (seconds), capped; 1 s when absent
    or unreadable."""
    try:
        value = float(response.headers.get("retry-after", "1"))
    except ValueError:
        value = 1.0
    if value != value or value < 0:  # NaN or negative
        value = 1.0
    return min(RETRY_AFTER_CAP_SECONDS, value)


def default_ws_connect():
    return _blocked_connect if network_blocked() else connect

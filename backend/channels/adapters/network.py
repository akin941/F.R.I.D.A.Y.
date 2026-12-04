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


def default_ws_connect():
    return _blocked_connect if network_blocked() else connect

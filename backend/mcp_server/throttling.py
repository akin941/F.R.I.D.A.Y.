"""Per-token rate limit of the MCP endpoint (Phase 17 D9): `MCP_RATE` per
`mcp` token, fail-closed (503) when the counter store is down."""

import logging

from django.conf import settings
from rest_framework.throttling import SimpleRateThrottle

from core.throttling import ThrottleBackendUnavailable, parse_rate

logger = logging.getLogger(__name__)


class McpTokenThrottle(SimpleRateThrottle):
    scope = "mcp"

    def get_rate(self):
        return settings.MCP_RATE

    def parse_rate(self, rate):
        return parse_rate(rate)

    def get_cache_key(self, request, view):
        token_id = getattr(getattr(request, "auth", None), "token_id", None)
        if token_id is None:
            return None
        return self.cache_format % {"scope": self.scope, "ident": token_id}

    def allow_request(self, request, view):
        try:
            return super().allow_request(request, view)
        except Exception as exc:
            logger.exception("Throttle backend unavailable for scope %s", self.scope)
            raise ThrottleBackendUnavailable() from exc

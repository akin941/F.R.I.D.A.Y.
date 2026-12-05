"""`POST /api/v1/mcp` -- Friday's MCP endpoint (Phase 17 D9, ADR-021
decision 10). Streamable HTTP, single JSON responses only.

In this order: `Host` must be in `DJANGO_ALLOWED_HOSTS` (Django's own
check, 400); any `Origin` header is refused (403: an MCP client is not a
browser, so a request carrying one is a page -- e.g. a DNS rebinding
attack -- and no CORS header is ever sent, `CORS_URLS_REGEX`); an
unsupported `MCP-Protocol-Version` header is a 400. Then the `mcp` token
(`McpTokenAuthentication`, the only authenticator here: every other kind
is a 403, a missing or bad token a 401), the channel check and the
per-token rate limit (`MCP_RATE`, fail-closed). Last, the switch: unless
`MCP_SERVER_ENABLED`, even a valid `mcp` token gets 404.

Every `tools/call` is audited `mcp.call` with the tool, a closed outcome
and the token's prefix -- never the arguments' text or the result.
"""

import json

from django.conf import settings
from django.http import Http404, HttpResponse, JsonResponse
from rest_framework.exceptions import PermissionDenied, UnsupportedMediaType, ValidationError
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.views import APIView

from accounts.authentication import TOKEN_PREFIX, McpTokenAuthentication
from audit.services import record_audit
from core.channels import CHANNEL_MCP, request_channel
from mcp_server.protocol import SUPPORTED_PROTOCOL_VERSIONS, handle, parse_error
from mcp_server.throttling import McpTokenThrottle
from mcp_server.tools import McpContext
from workspaces.models import Workspace

# Same audited identifier length as `accounts.authentication`: the fixed
# prefix plus 4 characters of the random part.
_AUDITED_PREFIX_LENGTH = len(TOKEN_PREFIX) + 4
MAX_BODY_BYTES = 256 * 1024


class IsMcpChannel(BasePermission):
    def has_permission(self, request, view):
        return request_channel(request) == CHANNEL_MCP


class McpEndpointView(APIView):
    authentication_classes = [McpTokenAuthentication]
    permission_classes = [IsAuthenticated, IsMcpChannel]
    throttle_classes = [McpTokenThrottle]
    # The body is read raw: JSON-RPC errors must be JSON-RPC shaped.
    parser_classes = []

    def initial(self, request, *args, **kwargs):
        request._request.get_host()  # DisallowedHost -> 400 outside DJANGO_ALLOWED_HOSTS
        if request.headers.get("Origin"):
            raise PermissionDenied("Browser requests are not accepted here.", code="origin")
        version = request.headers.get("MCP-Protocol-Version")
        if version and version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise ValidationError({"detail": "Unsupported MCP-Protocol-Version."})
        # Authentication first (every other credential keeps its 401/403
        # here, as on every route), then the switch: off -> 404 even for a
        # valid `mcp` token.
        super().initial(request, *args, **kwargs)
        if not settings.MCP_SERVER_ENABLED:
            raise Http404()

    def post(self, request):
        content_type = (request.content_type or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise UnsupportedMediaType(content_type or "none")
        # The declared length is checked before the body is read: an
        # oversized request is a JSON-RPC 413 without buffering it (and
        # before Django's own DATA_UPLOAD_MAX_MEMORY_SIZE could turn it into
        # a non-JSON-RPC 400). The read length is checked again below.
        if _declared_length(request) > MAX_BODY_BYTES:
            return _json(*_too_large())
        raw = request._request.body
        if len(raw) > MAX_BODY_BYTES:
            return _json(*_too_large())
        try:
            message = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            return _json(*parse_error())

        principal = request.auth
        workspace = Workspace.objects.for_actor(
            request.user, workspace=principal.bound_workspace_id
        ).first()
        if workspace is None:
            raise PermissionDenied("The token's workspace is not available.")
        ctx = McpContext(
            actor=request.user,
            workspace=workspace,
            scopes=frozenset(principal.scopes),
            token_id=principal.token_id,
        )
        token_prefix = _token_prefix(request)

        def audit(tool, outcome):
            record_audit(
                action="mcp.call",
                actor=request.user,
                workspace=workspace,
                metadata={
                    "tool": tool,
                    "outcome": outcome,
                    "token_prefix": token_prefix,
                    "token_id": principal.token_id,
                },
            )

        status, body = handle(message, ctx, audit)
        return _json(status, body)


def _token_prefix(request):
    _scheme, _, raw = request.headers.get("Authorization", "").partition(" ")
    return raw[:_AUDITED_PREFIX_LENGTH]


def _declared_length(request) -> int:
    """The request's `Content-Length` (0 when absent; a malformed value is
    0 too -- Django then reads no body, so the JSON parse fails)."""
    value = (request.META.get("CONTENT_LENGTH") or "").strip()
    if not (value.isascii() and value.isdigit()):
        return 0
    return int(value)


def _too_large():
    return 413, {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Request too large"},
    }


def _json(status, body):
    if body is None:
        return HttpResponse(status=status)
    return JsonResponse(body, status=status)

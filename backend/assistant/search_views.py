"""`GET /api/v1/assistant/search?q=&workspace=&limit=` (Phase 17 D6): the
`/chat` search box.

Default authentication (the trusted device's web session): every PAT kind,
a node secret and a node voice token are refused by authentication itself
(401). `IsWebChannel` and the human-actor check refuse every other
principal (an agent: 403). Any member of the workspace may search -- but only
the conversations they created (`assistant.search.scoped_messages`), so a
member or viewer of a company workspace never sees the owner's or another
member's turns. A workspace the actor does not belong to is a 404. Throttled
with the `chat` scope. Results carry ids, the conversation title, role,
input mode, date and a highlighted snippet; nothing is written.
"""

import uuid

from rest_framework import status
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant.search import (
    HIGHLIGHT_START,
    HIGHLIGHT_STOP,
    MAX_LIMIT,
    QUERY_MAX_CHARS,
    SearchError,
    search_messages,
)
from core.permissions import IsWebChannel
from core.throttling import ScopedRateThrottle
from workspaces.models import Workspace

DEFAULT_LIMIT = 10


class IsHumanActor(BasePermission):
    """An active, non-agent user: an agent principal never searches the
    owner's conversations."""

    message = "Only a person can search conversations."
    code = "permission_denied"

    def has_permission(self, request, view):
        user = request.user
        return bool(
            getattr(user, "is_authenticated", False)
            and user.is_active
            and not getattr(user, "is_agent", False)
        )


def _workspace(request):
    """The named workspace through `for_actor()`, else the actor's personal
    workspace. `None` for a malformed id or a workspace out of scope."""
    raw = request.query_params.get("workspace")
    workspaces = Workspace.objects.for_actor(request.user)
    if raw:
        try:
            uuid.UUID(str(raw))
        except ValueError:
            return None
        return workspaces.filter(pk=raw).first()
    return (
        workspaces.filter(type=Workspace.Type.PERSONAL, owner=request.user)
        .order_by("created_at")
        .first()
    )


def _limit(raw):
    if raw in (None, ""):
        return DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= MAX_LIMIT else None


def hit_payload(hit):
    return {
        "message_id": hit.message_id,
        "conversation_id": hit.conversation_id,
        "conversation_title": hit.conversation_title,
        "role": hit.role,
        "input_mode": hit.input_mode,
        "channel": hit.channel,
        "created_at": hit.created_at.isoformat(),
        "snippet": hit.snippet,
    }


def _bad_request(detail):
    return Response({"detail": detail, "code": "invalid"}, status=status.HTTP_400_BAD_REQUEST)


class SessionSearchView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel, IsHumanActor]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "chat"

    def get(self, request):
        q = request.query_params.get("q", "")
        if len(q) > QUERY_MAX_CHARS:
            return _bad_request(f"q must be at most {QUERY_MAX_CHARS} characters.")
        limit = _limit(request.query_params.get("limit"))
        if limit is None:
            return _bad_request(f"limit must be between 1 and {MAX_LIMIT}.")
        workspace = _workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            hits = search_messages(
                actor=request.user,
                workspace=workspace,
                q=q,
                limit=limit,
                include_local_only=True,  # the owner's own screen, no model
            )
        except SearchError:
            return _bad_request("q is required (1-200 characters of text).")
        return Response(
            {
                "workspace": str(workspace.pk),
                "highlight": {"start": HIGHLIGHT_START, "stop": HIGHLIGHT_STOP},
                "results": [hit_payload(hit) for hit in hits],
            }
        )

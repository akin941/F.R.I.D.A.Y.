"""The owner-only, web-only learning timeline API (Phase 18 D7).

Default authentication (the trusted device's web session): a PAT, a node
secret or a node voice token is refused by authentication itself (401).
Permission classes refuse every other web principal (an agent, a member, a
non-owner: 403); the services check the workspace owner over the web
again and refuse a company workspace (`personal_only`). Every row comes
through `for_actor()`; another workspace's item is a 404, and so is a
private or privacy-locked memory or a private fact (they are managed on
`/memory` only).

- `GET   /api/v1/journey[?workspace=&kind=&q=&before=]` -- one page (50) of
  the timeline, newest first; `next` is the cursor for `before`
- `GET   /api/v1/journey/<kind>/<id>` -- one item (+ a memory's content for
  the edit form, never for a personal one)
- `PATCH /api/v1/journey/<kind>/<id>` -- edit through the owner service
  (memory `title`/`content`, fact `statement`, intent `label`/`ttl_hours`)
- `POST  /api/v1/journey/<kind>/<id>/forget` -- archive / trash (reversible)
- `POST  /api/v1/journey/<kind>/<id>/restore`

No delete and no bulk endpoint: permanent purge stays the gate-class trash
view (ADR-009). Intents are created on the `/journey` form through
`/api/v1/intents` (the `intents` app's own door).
"""

import uuid

from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api_errors import service_error_response
from core.channels import request_channel
from core.permissions import IsOwner, IsWebChannel
from intents import services as intent_services
from journey import selectors, services
from memory import services as memory_services
from memory.graph import services as graph_services
from skills import services as skill_services
from workspaces.models import Workspace

_PERMISSIONS = [IsAuthenticated, IsWebChannel, IsOwner]

_FORBIDDEN = (
    services.JourneyPermissionDenied,
    skill_services.SkillPermissionDenied,
    memory_services.MemoryPermissionDenied,
    intent_services.IntentPermissionDenied,
)
_CONFLICT = (
    skill_services.SkillInvalidState,
    skill_services.SkillLimit,
    memory_services.InvalidTransition,
    graph_services.SupersedeOrder,
    intent_services.IntentInvalidTransition,
    intent_services.IntentLimit,
)
_SERVICE_ERRORS = (
    services.JourneyError,
    skill_services.SkillServiceError,
    skill_services.SkillPermissionDenied,
    memory_services.MemoryServiceError,
    intent_services.IntentServiceError,
)


def _error(exc):
    if isinstance(exc, _FORBIDDEN):
        code = status.HTTP_403_FORBIDDEN
    elif isinstance(exc, _CONFLICT):
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_400_BAD_REQUEST
    response = service_error_response(exc, code)
    if getattr(exc, "reason", ""):
        response.data["reason"] = exc.reason
    return response


def _not_found():
    return Response(status=status.HTTP_404_NOT_FOUND)


def _personal_workspace(request):
    """The actor's own personal workspace (or the `?workspace=` one they
    may see); None for an unknown id. The type is checked by the caller."""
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


def _owned_workspace(request):
    workspace = _personal_workspace(request)
    if workspace is None or str(workspace.owner_id) != str(request.user.pk):
        return None, _not_found()
    if workspace.type != Workspace.Type.PERSONAL:
        exc = services.JourneyPermissionDenied(
            "The journey lives in the personal workspace only.", reason="personal_only"
        )
        return None, _error(exc)
    return workspace, None


def _item(request, kind, item_id):
    """The row behind `<kind>/<id>` in the actor's own personal workspace,
    or None (404)."""
    if kind not in selectors.KINDS:
        return None, None
    workspace = (
        Workspace.objects.for_actor(request.user)
        .filter(type=Workspace.Type.PERSONAL, owner=request.user)
        .order_by("created_at")
        .first()
    )
    if workspace is None:
        return None, None
    return workspace, selectors.find(request.user, workspace, kind, item_id)


class JourneyListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace, refusal = _owned_workspace(request)
        if refusal is not None:
            return refusal
        kind = request.query_params.get("kind") or None
        if kind is not None and kind not in selectors.KINDS:
            return _error(services.JourneyInvalid("Unknown kind.", reason="kind_invalid"))
        try:
            cursor = selectors.parse_cursor(request.query_params.get("before"))
        except selectors.CursorInvalid:
            return _error(services.JourneyInvalid("Invalid cursor.", reason="cursor_invalid"))
        page = selectors.timeline(
            request.user,
            workspace,
            kind=kind,
            cursor=cursor,
            search=request.query_params.get("q", ""),
        )
        return Response(page)


class JourneyEditSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=255, required=False)
    content = serializers.CharField(required=False, trim_whitespace=False)
    statement = serializers.CharField(max_length=500, required=False)
    label = serializers.CharField(max_length=120, required=False, trim_whitespace=False)
    ttl_hours = serializers.IntegerField(required=False)

    def validate_content(self, value):
        if not value.strip():
            raise serializers.ValidationError("This field may not be blank.")
        return value


class JourneyItemView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, kind, item_id):
        _, row = _item(request, kind, item_id)
        if row is None:
            return _not_found()
        return Response(selectors.detail(kind, row))

    def patch(self, request, kind, item_id):
        workspace, row = _item(request, kind, item_id)
        if row is None:
            return _not_found()
        serializer = JourneyEditSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        personal = selectors.item_payload(kind, row)["personal"]
        try:
            updated = services.edit(
                actor=request.user,
                channel=request_channel(request),
                kind=kind,
                row=row,
                fields=dict(serializer.validated_data),
                personal=personal,
            )
        except _SERVICE_ERRORS as exc:
            return _error(exc)
        return _payload(request, workspace, kind, updated.pk)


def _payload(request, workspace, kind, row_id):
    row = selectors.find(request.user, workspace, kind, row_id)
    if row is None:
        # Still a success: the item left the timeline's view.
        return Response({"kind": kind, "id": str(row_id), "removed": True})
    return Response(selectors.item_payload(kind, row))


class _ActionView(APIView):
    permission_classes = _PERMISSIONS
    action = None

    def post(self, request, kind, item_id):
        workspace, row = _item(request, kind, item_id)
        if row is None:
            return _not_found()
        try:
            updated = self.action(
                actor=request.user, channel=request_channel(request), kind=kind, row=row
            )
        except _SERVICE_ERRORS as exc:
            return _error(exc)
        return _payload(request, workspace, kind, updated.pk)


class JourneyForgetView(_ActionView):
    action = staticmethod(services.forget)


class JourneyRestoreView(_ActionView):
    action = staticmethod(services.restore)

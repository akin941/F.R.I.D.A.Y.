"""The owner-only, web-only standing-intent API (Phase 18 D6).

Default authentication (the trusted device's web session): a PAT, a node
secret or a node voice token is refused by authentication itself (401).
Permission classes refuse every other web principal (an agent, a member, a
non-owner: 403); the services check the workspace owner over the web again
(`core.owner_web`) and refuse a company workspace (`personal_only`).
Workspaces and intents are resolved through `for_actor()`; another
workspace's intent is a 404.

- `GET  /api/v1/intents[?workspace=&trashed=1]` -- the intents, plus
  `notices_enabled` (whether the heartbeat delivers their notice now: true,
  false, or null when unknown) and the active cap
- `POST /api/v1/intents[?workspace=]` `{"event_kind", "subject"?,
  "condition"?, "label"?, "ttl_hours"?}` -- the `/journey` form's create
- `GET  /api/v1/intents/kinds[?workspace=]` -- the supported kinds, each
  with its closed conditions and its current subjects (from the owning
  app's `core.events` callback; labels are data)
- `GET  /api/v1/intents/<id>`, `PATCH` `{"label"?, "ttl_hours"?}`
- `POST /api/v1/intents/<id>/cancel` -- to the trash (reversible)
- `POST /api/v1/intents/<id>/restore`

There is no delete (permanent purge is the gate-class `purge_trash`) and no
bulk endpoint.
"""

import uuid

from django.conf import settings
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core import events, probes
from core.api_errors import service_error_response
from core.channels import request_channel
from core.permissions import IsOwner, IsWebChannel
from intents import services
from intents.models import StandingIntent
from workspaces.models import Workspace

_PERMISSIONS = [IsAuthenticated, IsWebChannel, IsOwner]


def _workspace(request):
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


def _owns(request, workspace):
    return workspace is not None and str(workspace.owner_id) == str(request.user.pk)


def _not_found():
    return Response(status=status.HTTP_404_NOT_FOUND)


def _personal_only():
    exc = services.IntentPermissionDenied(
        "Standing intents live in the personal workspace only.", reason="personal_only"
    )
    return _error(exc)


def _error(exc):
    if isinstance(exc, services.IntentPermissionDenied):
        code = status.HTTP_403_FORBIDDEN
    elif isinstance(exc, (services.IntentDraftAlreadyConfirmed, services.IntentLimit)):
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_400_BAD_REQUEST
    response = service_error_response(exc, code)
    if getattr(exc, "reason", ""):
        response.data["reason"] = exc.reason
    return response


def condition_label(condition):
    _, _, value = (condition or "").partition("=")
    return services.CONDITION_PHRASES.get(value, value) if value else ""


def intent_payload(intent):
    return {
        "id": str(intent.pk),
        "label": intent.label,
        "event_kind": intent.event_kind,
        "kind_label": services.KIND_PHRASES.get(intent.event_kind, services.GENERIC_PHRASE),
        "subject": intent.subject,
        # Display only: may be client-supplied text (a node name). The web
        # renders it as plain text; it never reaches a notice or a prompt.
        "subject_label": intent.subject_label,
        "condition": intent.condition,
        "condition_label": condition_label(intent.condition),
        "origin": intent.origin,
        "status": intent.status,
        "created_at": intent.created_at.isoformat(),
        "expires_at": intent.expires_at.isoformat(),
        "fired_at": intent.fired_at.isoformat() if intent.fired_at else None,
        "deleted_at": intent.deleted_at.isoformat() if intent.deleted_at else None,
    }


def kinds_payload(workspace, actor):
    out = []
    for name in services.SUPPORTED_KINDS:
        kind = events.get_kind(name)
        if kind is None:
            continue
        out.append(
            {
                "event_kind": name,
                "label": services.KIND_PHRASES.get(name, services.GENERIC_PHRASE),
                "conditions": [
                    {"value": condition, "label": condition_label(condition)}
                    for condition in kind.conditions
                ],
                "subjects": [
                    {"id": subject, "label": label}
                    for subject, label in events.list_subjects(name, workspace, actor)
                ],
            }
        )
    return out


class IntentCreateSerializer(serializers.Serializer):
    event_kind = serializers.CharField(max_length=80)
    subject = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    condition = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    label = serializers.CharField(
        max_length=120, required=False, allow_blank=True, default="", trim_whitespace=False
    )
    ttl_hours = serializers.IntegerField(required=False, allow_null=True, default=None)


class IntentUpdateSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=120, required=False, trim_whitespace=False)
    ttl_hours = serializers.IntegerField(required=False)


class IntentListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        if workspace.type != Workspace.Type.PERSONAL:
            return _personal_only()
        trashed = request.query_params.get("trashed") in ("1", "true")
        rows = StandingIntent.all_objects.for_actor(request.user, workspace=workspace).filter(
            deleted_at__isnull=not trashed
        )
        return Response(
            {
                "intents": [intent_payload(row) for row in rows.order_by("-created_at")[:200]],
                "notices_enabled": probes.notice_delivery_enabled(workspace),
                "active": services.active_count(workspace),
                "max_active": int(settings.INTENTS_MAX_ACTIVE),
            }
        )

    def post(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        serializer = IntentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            intent = services.create_intent(
                workspace=workspace,
                actor=request.user,
                channel=request_channel(request),
                event_kind=data["event_kind"],
                subject=data["subject"],
                condition=data["condition"],
                label=data["label"],
                ttl_hours=data["ttl_hours"],
                origin=StandingIntent.Origin.FORM,
            )
        except services.IntentServiceError as exc:
            return _error(exc)
        payload = intent_payload(intent)
        payload["notices_enabled"] = probes.notice_delivery_enabled(workspace)
        return Response(payload, status=status.HTTP_201_CREATED)


class IntentKindsView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        if workspace.type != Workspace.Type.PERSONAL:
            return _personal_only()
        return Response({"kinds": kinds_payload(workspace, request.user)})


def _intent(request, intent_id):
    return (
        StandingIntent.all_objects.for_actor(request.user)
        .filter(pk=intent_id, workspace__owner=request.user)
        .select_related("workspace")
        .first()
    )


class IntentDetailView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, intent_id):
        intent = _intent(request, intent_id)
        if intent is None:
            return _not_found()
        payload = intent_payload(intent)
        payload["notices_enabled"] = probes.notice_delivery_enabled(intent.workspace)
        return Response(payload)

    def patch(self, request, intent_id):
        intent = _intent(request, intent_id)
        if intent is None:
            return _not_found()
        serializer = IntentUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            intent = services.update_intent(
                intent=intent,
                actor=request.user,
                channel=request_channel(request),
                label=data.get("label"),
                ttl_hours=data.get("ttl_hours"),
            )
        except services.IntentServiceError as exc:
            return _error(exc)
        return Response(intent_payload(intent))


class IntentCancelView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, intent_id):
        intent = _intent(request, intent_id)
        if intent is None:
            return _not_found()
        try:
            intent = services.cancel_intent(
                intent=intent, actor=request.user, channel=request_channel(request)
            )
        except services.IntentServiceError as exc:
            return _error(exc)
        return Response(intent_payload(intent))


class IntentRestoreView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, intent_id):
        intent = _intent(request, intent_id)
        if intent is None:
            return _not_found()
        try:
            intent = services.restore_intent(
                intent=intent, actor=request.user, channel=request_channel(request)
            )
        except services.IntentServiceError as exc:
            return _error(exc)
        return Response(intent_payload(intent))

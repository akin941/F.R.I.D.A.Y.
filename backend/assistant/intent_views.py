"""Confirming a chat standing-intent draft (Phase 18 D6, ADR-022 decision 5).

`POST /api/v1/ai/intent-drafts/<message_id>/confirm`
`{"label"?, "ttl_hours"?}` -- owner, web only (a PAT, a node secret or a
node voice token is refused by authentication; an agent, a member or a
non-owner by the permission classes; the service checks the workspace owner
over the web again). The message must be the owner's own `standing_intent`
user message in a conversation they can see (`for_actor()`; else 404). The
kind, subject and condition come from the stored draft, never from the
request; the owner may change only the label and the TTL. The subject is
re-validated by the owning app's `core.events` callback at confirm time
(`intent.subject_invalid` if it went away). A draft is confirmed at most
once (`intent.draft_already_confirmed`, 409). Confirm-class: no
`ApprovalRequest`, no effect -- the intent only ever produces a notice.

The answer carries `notices_enabled`: whether the heartbeat delivers the
notice right now, so the card can tell the owner when it would not.
"""

from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant.models import Message
from core import probes
from core.api_errors import service_error_response
from core.channels import request_channel, scoped_for_actor
from core.permissions import IsOwner, IsWebChannel
from intents import services as intent_services
from intents.models import StandingIntent


class ConfirmIntentDraftSerializer(serializers.Serializer):
    label = serializers.CharField(
        max_length=120, required=False, allow_blank=True, trim_whitespace=False
    )
    ttl_hours = serializers.IntegerField(required=False, allow_null=True)


def _error(exc):
    if isinstance(exc, intent_services.IntentPermissionDenied):
        code = status.HTTP_403_FORBIDDEN
    elif isinstance(
        exc, (intent_services.IntentDraftAlreadyConfirmed, intent_services.IntentLimit)
    ):
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_400_BAD_REQUEST
    response = service_error_response(exc, code)
    if getattr(exc, "reason", ""):
        response.data["reason"] = exc.reason
    return response


class ConfirmIntentDraftView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel, IsOwner]

    def post(self, request, message_id):
        message = (
            scoped_for_actor(request, Message.objects)
            .filter(
                pk=message_id,
                role=Message.Role.USER,
                intent=Message.Intent.STANDING_INTENT,
                created_by=request.user,
            )
            .select_related("workspace", "conversation")
            .first()
        )
        if message is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        serializer = ConfirmIntentDraftSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        draft = message.intent_payload or {}
        label = serializer.validated_data.get("label")
        ttl_hours = serializer.validated_data.get("ttl_hours")
        try:
            intent = intent_services.create_intent(
                workspace=message.workspace,
                actor=request.user,
                channel=request_channel(request),
                event_kind=str(draft.get("event_kind") or ""),
                subject=str(draft.get("subject") or ""),
                condition=str(draft.get("condition") or ""),
                label=label if label else str(draft.get("label") or ""),
                ttl_hours=ttl_hours if ttl_hours is not None else draft.get("ttl_hours"),
                origin=StandingIntent.Origin.CHAT,
                draft_ref=message.pk,
            )
        except intent_services.IntentServiceError as exc:
            return _error(exc)
        return Response(
            {
                "id": str(intent.pk),
                "label": intent.label,
                "status": intent.status,
                "expires_at": intent.expires_at.isoformat(),
                "notices_enabled": probes.notice_delivery_enabled(message.workspace),
            },
            status=status.HTTP_201_CREATED,
        )

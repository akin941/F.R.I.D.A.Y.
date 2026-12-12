"""The Workshop API, branch 2a (Phase 7 brief D7): `POST calls`,
`GET calls/<id>` and `GET builds/<id>/receipt`.

The same doors as branch 1's views (`views.py`): the owner's trusted web
session only (a PAT, a node secret or a node voice token is refused by
authentication, 401; an agent, a member or a non-owner by the permission
classes, 403), the owner's personal workspace only (a company workspace is
403 `personal_only`), every row through `for_actor()` (another workspace's
build or call is a 404, and so is a trashed build's). `POST calls` is a
confirm-class in-app action (ADR-008/009): the owner's click is the confirm;
it spends money, which is what the D6 caps are for. Responses are
`application/json` data; nothing here renders a prompt, a title or a label.
"""

from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.modules.workshop import builder, services
from apps.modules.workshop.models import ProviderClass, WorkshopCall
from apps.modules.workshop.views import (
    _PERMISSIONS,
    _build,
    _error,
    _not_found,
    _owned_workspace,
    _scoped_builds,
)
from core.channels import request_channel
from core.context import get_request_id


def call_payload(call):
    follow_up = call.follow_ups.order_by("created_at").values_list("pk", flat=True).first()
    return {
        "id": str(call.pk),
        "build": str(call.build_id),
        "kind": call.kind,
        "status": call.status,
        "error_code": call.error_code,
        "error_reason": call.error_reason,
        "error_path": call.error_path,
        "classified_as": call.classified_as,
        "base_version": call.base_version.number if call.base_version_id else None,
        "result_version": call.result_version.number if call.result_version_id else None,
        "routed_by": str(call.routed_by_id) if call.routed_by_id else None,
        "follow_up": str(follow_up) if follow_up else None,
        "draft": str(call.draft_id) if call.draft_id else None,
        # Phase 7b D9: the picture a `build_from_image` call used (its id
        # while it exists; the sha256 and the cloud flag stay).
        "reference": str(call.reference_id) if call.reference_id else None,
        "from_image": bool(call.reference_sha256),
        "image_cloud_allowed": call.reference_cloud_allowed,
        "created_at": call.created_at.isoformat(),
        "started_at": call.started_at.isoformat() if call.started_at else None,
        "finished_at": call.finished_at.isoformat() if call.finished_at else None,
    }


class CallRequestSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=20_000, trim_whitespace=False, allow_blank=True)
    mode = serializers.ChoiceField(choices=builder.MODES)
    build = serializers.UUIDField(required=False, allow_null=True)
    # Only for a new build (the "local model only" switch); an existing
    # build keeps its own (PATCH builds/<id>).
    provider_class = serializers.ChoiceField(
        choices=ProviderClass.values, required=False, default=ProviderClass.ANY
    )
    # Phase 7b D4: the live voice draft the text came from (marked used).
    draft = serializers.UUIDField(required=False, allow_null=True)
    # Phase 7b D9: a picture (`POST references`) for a new build (`mode: new`).
    reference = serializers.UUIDField(required=False, allow_null=True)


class CallListView(APIView):
    """`POST calls`: `{text, mode: auto|new|change, build?, provider_class?,
    draft?, reference?}` -> 202 `{call}`. A `draft` that is not the
    workspace's live draft is `invalid` (400); so is a `reference` that is
    not the workspace's live, usable picture, or one with a mode other than
    `new`; nothing is created."""

    permission_classes = _PERMISSIONS

    def post(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        serializer = CallRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"detail": "Invalid request.", "code": "invalid", "errors": serializer.errors},
                status=400,
            )
        data = serializer.validated_data
        build = None
        if data.get("build"):
            build = _build(request, data["build"])
            if build is None or build.workspace_id != workspace.pk:
                return _not_found()
        try:
            call = builder.request_call(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                text=data["text"],
                mode=data["mode"],
                build=build,
                provider_class=data["provider_class"],
                request_id=get_request_id() or "",
                draft=data.get("draft"),
                reference=data.get("reference"),
            )
        except services.WorkshopError as exc:
            return _error(exc)
        return Response({"call": call_payload(call)}, status=status.HTTP_202_ACCEPTED)


class CallDetailView(APIView):
    """`GET calls/<id>`: status, error code/reason, routing, result."""

    permission_classes = _PERMISSIONS

    def get(self, request, call_id):
        call = (
            WorkshopCall.objects.for_actor(request.user)
            .filter(pk=call_id, build__in=_scoped_builds(request).values("pk"))
            .select_related("base_version", "result_version")
            .first()
        )
        if call is None:
            return _not_found()
        return Response(call_payload(call))


class ReceiptView(APIView):
    """`GET builds/<id>/receipt`: the D5 cost receipt, from ModelUsage only."""

    permission_classes = _PERMISSIONS

    def get(self, request, build_id):
        build = _build(request, build_id)
        if build is None:
            return _not_found()
        # Phase 7b D11: the studio finishes' card costs, from media's jobs,
        # labelled as the `image` budget's (not part of `total_usd`).
        from apps.modules.workshop import finish

        return Response({**builder.receipt(build), **finish.receipt_lines(build)})

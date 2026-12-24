"""The owner-only, web-only generated-image API (Phase 19 D7).

Default authentication (the trusted device's web session): a PAT, a node
secret or a node voice token is refused by authentication itself (401).
Permission classes refuse every other web principal (an agent, a member, a
non-owner: 403); the services check the workspace owner over the web again
(`core.owner_web`) and refuse a company workspace (`personal_only`).
Workspaces and images are resolved through `for_actor()`; another
workspace's image is a 404.

- `GET  /api/v1/media/images[?workspace=&trashed=1]` -- the images (never
  the bytes: `.defer("image")`), storage used vs cap, retention windows
- `GET  /api/v1/media/images/<id>` -- the bytes, `Content-Type` from the
  signature check, `nosniff`, `Content-Security-Policy: default-src 'none';
  sandbox`, `inline`, `private, no-store`
- `POST /api/v1/media/images/<id>/keep` `{"kept": bool}`
- `POST /api/v1/media/images/<id>/trash` -- to the trash (reversible)
- `POST /api/v1/media/images/<id>/restore`
- `GET  /api/v1/media/options[?workspace=]` -- sizes, provider classes on
  offer, budget and storage (the `/media` form)
- `GET  /api/v1/media/references/<id>` -- a live reference picture's bytes
  for the `image_generate` card (Phase 7b D10), re-checked by
  `inspect_input`, with the image headers above; a company workspace's is a
  403 `personal_only`. References are never listed.

There is no delete: permanent purge is the gate-class `purge_trash`
(`image_ids`). Cards are created through `POST /api/v1/approvals/requests`.
"""

import uuid

from django.conf import settings
from django.http import HttpResponse
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_core import images as image_checks
from core.api_errors import service_error_response
from core.channels import request_channel
from core.negotiation import BinaryContentNegotiation
from core.permissions import IsOwner, IsWebChannel
from media import services
from media.image_generate import MAX_PROMPT_CHARS, TOOL_NAME
from media.models import GeneratedImage, ImageReference
from workspaces.models import Workspace

_PERMISSIONS = [IsAuthenticated, IsWebChannel, IsOwner]
_LIST_LIMIT = 200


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


def _error(exc):
    if isinstance(exc, services.MediaPermissionDenied):
        code = status.HTTP_403_FORBIDDEN
    else:
        code = status.HTTP_400_BAD_REQUEST
    response = service_error_response(exc, code)
    if getattr(exc, "reason", ""):
        response.data["reason"] = exc.reason
    return response


def _personal_only():
    return _error(
        services.MediaPermissionDenied(
            "Generated images live in the personal workspace only.", reason="personal_only"
        )
    )


def _prompt_of(image):
    payload = getattr(image.job.approval_request, "payload", None) or {}
    if payload.get("tool") != TOOL_NAME:
        return ""
    return str((payload.get("arguments") or {}).get("prompt", ""))[:MAX_PROMPT_CHARS]


def image_payload(image):
    expires = services.expires_at(image)
    purge = services.purge_at(image)
    return {
        "id": str(image.pk),
        "created_at": image.created_at.isoformat(),
        "width": image.width,
        "height": image.height,
        "size": image.size,
        "content_type": image.content_type,
        "provider": image.provider,
        "cost": str(image.cost),
        "kept": image.kept,
        "deleted_at": image.deleted_at.isoformat() if image.deleted_at else None,
        "expires_at": expires.isoformat() if expires else None,
        "purge_at": purge.isoformat() if purge else None,
        # The owner's own text (from the card they approved): data, rendered
        # as plain text, never a prompt or a notice.
        "prompt": _prompt_of(image),
        "approval_request_id": str(image.job.approval_request_id),
    }


def _list_queryset(request, workspace):
    return (
        GeneratedImage.all_objects.for_actor(request.user, workspace=workspace)
        .defer("image")
        .select_related("job__approval_request")
    )


class ImageListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        if workspace.type != Workspace.Type.PERSONAL:
            return _personal_only()
        trashed = request.query_params.get("trashed") in ("1", "true")
        rows = _list_queryset(request, workspace).filter(deleted_at__isnull=not trashed)
        return Response(
            {
                "images": [
                    image_payload(row) for row in rows.order_by("-created_at")[:_LIST_LIMIT]
                ],
                "storage": services.storage_summary(workspace),
                "retention_days": int(settings.IMAGE_RETENTION_DAYS),
                "trash_retention_days": int(settings.TRASH_RETENTION_DAYS),
            }
        )


class MediaOptionsView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        if workspace.type != Workspace.Type.PERSONAL:
            return _personal_only()
        local_available = bool(services.candidates("local"))
        classes = ["local"]
        if services.cloud_available():
            classes.append("any")
        return Response(
            {
                "sizes": list(settings.IMAGE_SIZES),
                "default_size": settings.IMAGE_DEFAULT_SIZE,
                "provider_classes": classes,
                "local_available": local_available,
                "max_prompt_chars": MAX_PROMPT_CHARS,
                "budget": services.budget_summary(),
                "storage": services.storage_summary(workspace),
                "images_today": services.images_today(workspace),
                "max_per_day": int(settings.IMAGE_MAX_PER_DAY),
            }
        )


def _image(request, image_id, *, with_bytes=False):
    queryset = GeneratedImage.all_objects.for_actor(request.user).filter(
        pk=image_id, workspace__owner=request.user, workspace__type=Workspace.Type.PERSONAL
    )
    if not with_bytes:
        queryset = queryset.defer("image")
    return queryset.select_related("workspace", "job__approval_request").first()


def _image_response(data, content_type, filename):
    response = HttpResponse(data, content_type=content_type)
    response["Content-Length"] = str(len(data))
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    extension = content_type.split("/", 1)[1]
    response["Content-Disposition"] = f'inline; filename="{filename}.{extension}"'
    return response


class ImageDetailView(APIView):
    """The bytes, for the workspace owner over the web only. The stored
    bytes are re-checked by signature before they are served; anything that
    no longer passes is a 404, never served as something else."""

    content_negotiation_class = BinaryContentNegotiation
    permission_classes = _PERMISSIONS

    def get(self, request, image_id):
        image = _image(request, image_id, with_bytes=True)
        if image is None:
            return _not_found()
        data = bytes(image.image)
        try:
            info = image_checks.inspect(data)
        except image_checks.InvalidImage:
            return _not_found()
        return _image_response(data, info.content_type, "friday-image")


class ReferenceDetailView(APIView):
    """A live reference picture's bytes (Phase 7b D10), for the workspace
    owner over the web only -- the card shows it. Re-checked by
    `inspect_input` (exactly what the sanitiser keeps) before it is served;
    a picture that no longer passes, a trashed reference or another owner's
    is a 404."""

    content_negotiation_class = BinaryContentNegotiation
    permission_classes = _PERMISSIONS

    def get(self, request, reference_id):
        reference = (
            ImageReference.objects.for_actor(request.user)
            .filter(pk=reference_id, workspace__owner=request.user)
            .select_related("workspace")
            .first()
        )
        if reference is None:
            return _not_found()
        if reference.workspace.type != Workspace.Type.PERSONAL:
            return _personal_only()
        data = bytes(reference.image)
        try:
            info = image_checks.inspect_input(data)
        except image_checks.InvalidImage:
            return _not_found()
        return _image_response(data, info.content_type, "reference")


class KeepSerializer(serializers.Serializer):
    kept = serializers.BooleanField()


class _ActionView(APIView):
    permission_classes = _PERMISSIONS

    def _act(self, request, image_id, action, **kwargs):
        image = _image(request, image_id)
        if image is None:
            return _not_found()
        try:
            row = action(
                image=image, actor=request.user, channel=request_channel(request), **kwargs
            )
        except services.MediaServiceError as exc:
            return _error(exc)
        return Response(image_payload(_image(request, row.pk)))


class ImageKeepView(_ActionView):
    def post(self, request, image_id):
        serializer = KeepSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self._act(
            request, image_id, services.set_kept, kept=serializer.validated_data["kept"]
        )


class ImageTrashView(_ActionView):
    def post(self, request, image_id):
        return self._act(request, image_id, services.trash_image)


class ImageRestoreView(_ActionView):
    def post(self, request, image_id):
        return self._act(request, image_id, services.restore_image)

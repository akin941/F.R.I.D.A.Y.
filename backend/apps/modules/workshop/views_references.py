"""The Workshop picture API, Phase 7b branch 3 (brief D8, D13):

- `POST references` -- `multipart/form-data`: one `image` file part and an
  optional `provider_class` (`local` default | `any`); `MultiPartParser`
  only (a JSON body is 415). The streamed size guard (the
  `voice/views.py` pattern): a declared `Content-Length` above
  `AI_VISION_MAX_BYTES` + 64 KiB is 413 before parsing; then
  `core.uploads.MaxSizeUploadHandler` counts the bytes actually received
  ahead of Django's memory and temporary-file handlers (a 4 MiB picture is
  above the 2.5 MB in-memory threshold, so a large part spills to a
  temporary file, read once and closed -- nothing is written under
  MEDIA_ROOT) and aborts past `AI_VISION_MAX_BYTES`: 413
  `workshop_reference_too_large`, nothing stored. Then the service
  sanitises and stores (`references.add_reference`). The client's file name
  and content type are never read.
- `GET references` / `GET references/trash` -- the pictures, never the
  bytes (`.defer("image")`), with the caps.
- `GET references/<id>/image` -- the bytes, re-checked by
  `ai_core.images.inspect_input` before they are served, with the media
  headers (`nosniff`, `default-src 'none'; sandbox`, `private, no-store`,
  `inline; filename="reference.<ext>"`). Trashed pictures are served too
  (the trash list shows them); anything that no longer passes is a 404.
- `POST references/<id>/trash` / `restore` -- ADR-009.
- `POST references/from-media` (branch 5) -- a copy of one of the owner's
  generated images (`ReferenceFromMediaView`).

The same doors as every Workshop view: the owner's trusted web session only
(PATs, node secrets and voice tokens are refused by authentication, 401; an
agent, a member or a non-owner by the permission classes, 403), the owner's
personal workspace only (`personal_only`), every row through `for_actor()`
(another workspace's picture is a 404). Writes are confirm-class in-app
actions (no approval card); no endpoint here calls a model.
"""

from django.core.files.uploadhandler import MemoryFileUploadHandler, TemporaryFileUploadHandler
from django.http import HttpResponse
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_core import images
from apps.modules.workshop import references, services
from apps.modules.workshop.models import ProviderClass, WorkshopReference
from apps.modules.workshop.views import _PERMISSIONS, _error, _not_found, _owned_workspace
from core.channels import request_channel
from core.negotiation import BinaryContentNegotiation
from core.uploads import MaxSizeUploadHandler
from workspaces.models import Workspace

LIST_LIMIT = 200


def reference_payload(reference):
    return {
        "id": str(reference.pk),
        "content_type": reference.content_type,
        "width": reference.width,
        "height": reference.height,
        "size": reference.size,
        "sha256": reference.sha256,
        "source": reference.source,
        "provider_class": reference.provider_class,
        "build": str(reference.build_id) if reference.build_id else None,
        "created_at": reference.created_at.isoformat(),
        "deleted_at": reference.deleted_at.isoformat() if reference.deleted_at else None,
        "image_url": f"/api/workshop/references/{reference.pk}/image",
    }


def _scoped(request, *, trashed=None):
    """The owner's pictures through `for_actor()`, never the bytes.
    `trashed`: None = live and trashed, False = live, True = trashed."""
    manager = WorkshopReference.objects if trashed is False else WorkshopReference.all_objects
    queryset = (
        manager.for_actor(request.user)
        .filter(workspace__owner=request.user, workspace__type=Workspace.Type.PERSONAL)
        .defer("image")
    )
    if trashed:
        queryset = queryset.filter(deleted_at__isnull=False)
    return queryset


def _too_large():
    return _error(references.WorkshopReferenceTooLarge("The picture is too large."))


def _content_length(request):
    try:
        return int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return 0


class ReferenceListView(APIView):
    """`GET references` (live pictures, newest first) and `POST references`
    (one multipart upload) -> 201 `{reference}`."""

    permission_classes = _PERMISSIONS
    parser_classes = [MultiPartParser]

    def get(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        rows = _scoped(request, trashed=False).filter(workspace=workspace)
        return Response(
            {
                "references": [
                    reference_payload(row) for row in rows.order_by("-created_at")[:LIST_LIMIT]
                ],
                "limits": references.limits(workspace),
            }
        )

    def post(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        if _content_length(request) > references.max_request_bytes():
            return _too_large()
        size_guard = MaxSizeUploadHandler(request, max_size=references.max_upload_bytes())
        request.upload_handlers = [
            size_guard,
            MemoryFileUploadHandler(request),
            TemporaryFileUploadHandler(request),
        ]
        data = request.data  # parses (415 for anything but multipart)
        if size_guard.aborted:
            return _too_large()
        upload = request.FILES.get("image")
        provider_class = data.get("provider_class") or ProviderClass.LOCAL
        if upload is None or provider_class not in ProviderClass.values:
            for part in request.FILES.values():
                part.close()
            return Response(
                {
                    "detail": "One `image` file part and an optional provider class.",
                    "code": "invalid",
                },
                status=400,
            )
        try:
            # Read once (a spilled part is a temporary file), then closed
            # (a temporary file is deleted on close).
            raw = upload.read(references.max_upload_bytes() + 1)
        finally:
            for part in request.FILES.values():
                part.close()
        if len(raw) > references.max_upload_bytes():
            return _too_large()
        try:
            reference = references.add_reference(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                data=raw,
                provider_class=provider_class,
            )
        except services.WorkshopError as exc:
            return _error(exc)
        finally:
            del raw
        row = _scoped(request).get(pk=reference.pk)
        return Response({"reference": reference_payload(row)}, status=status.HTTP_201_CREATED)


class ReferenceTrashListView(APIView):
    """`GET references/trash`: trashed pictures, newest trash move first."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        rows = _scoped(request, trashed=True).filter(workspace=workspace)
        return Response(
            {
                "references": [
                    reference_payload(row) for row in rows.order_by("-deleted_at")[:LIST_LIMIT]
                ],
                "limits": references.limits(workspace),
            }
        )


class ReferenceImageView(APIView):
    """`GET references/<id>/image`: the stored (sanitised) bytes, re-checked
    before they are served; anything that no longer passes is a 404."""

    content_negotiation_class = BinaryContentNegotiation
    permission_classes = _PERMISSIONS

    def get(self, request, reference_id):
        row = (
            WorkshopReference.all_objects.for_actor(request.user)
            .filter(
                pk=reference_id,
                workspace__owner=request.user,
                workspace__type=Workspace.Type.PERSONAL,
            )
            .only("pk", "image", "workspace")
            .first()
        )
        if row is None:
            return _not_found()
        data = bytes(row.image)
        try:
            info = images.inspect_input(data)
        except images.InvalidImage:
            return _not_found()
        response = HttpResponse(data, content_type=info.content_type)
        response["Content-Length"] = str(len(data))
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        extension = "png" if info.content_type == images.PNG else "jpg"
        response["Content-Disposition"] = f'inline; filename="reference.{extension}"'
        return response


class _ReferenceActionView(APIView):
    permission_classes = _PERMISSIONS
    trashed = False
    action = None

    def post(self, request, reference_id):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        row = (
            _scoped(request, trashed=self.trashed)
            .filter(pk=reference_id, workspace=workspace)
            .select_related("workspace")
            .first()
        )
        if row is None:
            return _not_found()
        try:
            type(self).action(reference=row, actor=request.user, channel=request_channel(request))
        except services.WorkshopError as exc:
            return _error(exc)
        return Response({"reference": reference_payload(_scoped(request).get(pk=row.pk))})


class ReferenceTrashView(_ReferenceActionView):
    action = references.trash_reference


class ReferenceRestoreView(_ReferenceActionView):
    trashed = True
    action = references.restore_reference


class ReferenceFromMediaView(APIView):
    """`POST references/from-media` `{image_id, provider_class?}` -> 201
    `{reference}` (Phase 7b branch 5, D8 "Görseller'den seç"): a copy of
    one of the owner's live generated images, read only through
    `media.services.read_owned_image` and sanitised again (a WebP image is
    refused `workshop_reference_invalid`, reason `unknown_type`). Anything
    the owner may not read -- another owner's image, a trashed one, a
    malformed id -- is a 404. `read_owned_image` takes no channel, so the
    doors are this view's: the owner's web session (`IsWebChannel`,
    `IsOwner`), the personal workspace (`personal_only`), never unattended
    (`references.add_from_media` -> `services.require_owner`)."""

    permission_classes = _PERMISSIONS

    def post(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        image_id = request.data.get("image_id")
        provider_class = request.data.get("provider_class") or ProviderClass.LOCAL
        if not isinstance(image_id, str) or provider_class not in ProviderClass.values:
            return Response(
                {"detail": "An `image_id` and an optional provider class.", "code": "invalid"},
                status=400,
            )
        try:
            reference = references.add_from_media(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                image_id=image_id,
                provider_class=provider_class,
            )
        except services.WorkshopError as exc:
            return _error(exc)
        if reference is None:
            return _not_found()
        row = _scoped(request).get(pk=reference.pk)
        return Response({"reference": reference_payload(row)}, status=status.HTTP_201_CREATED)

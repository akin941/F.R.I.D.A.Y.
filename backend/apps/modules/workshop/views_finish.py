"""The Workshop studio finish API, Phase 7b branch 5 (brief D11, D13):

- `POST builds/<id>/versions/<n>/finish` -- `multipart/form-data`: one
  `snapshot` file part (the page's PNG of the stage, labels off, on the
  neutral grey background) and the fields `style`, `note`, `size`,
  `provider_class`; `MultiPartParser` only (a JSON body is 415). The same
  streamed size guard as `POST references` (a declared `Content-Length`
  above `AI_VISION_MAX_BYTES` + 64 KiB is 413 before parsing; then
  `core.uploads.MaxSizeUploadHandler` ahead of Django's memory and
  temporary-file handlers): 413 `workshop_reference_too_large`, nothing
  stored. Then `finish.request_finish` stores the media reference and
  creates the gated `image_generate` card in one transaction -> 201
  `{finish}`. No model call: the card runs only after the owner approves it
  on `/approvals`.
- `GET builds/<id>/finishes` -- the build's finishes, each with the card's
  live state and, once done, the media `image_id` (the page shows an
  `<img>` of `/api/media/images/<id>`).

`media.services.store_reference` takes no channel argument, so the doors
are enforced HERE, before it is reached (and again by the service's own
`require_owner`): the owner's trusted web session only (`IsWebChannel` +
`IsOwner`; PATs, node secrets and voice tokens are refused by
authentication, 401; an agent, a member or a non-owner by the permission
classes, 403), the owner's personal workspace only (`personal_only`),
never unattended, every row through `for_actor()` (another workspace's
build is a 404).
"""

from django.core.files.uploadhandler import MemoryFileUploadHandler, TemporaryFileUploadHandler
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.modules.workshop import finish, references, services
from apps.modules.workshop.models import ProviderClass, WorkshopFinish
from apps.modules.workshop.views import _PERMISSIONS, _build, _error, _not_found, _owned_workspace
from apps.modules.workshop.views_references import _content_length, _too_large
from core.channels import request_channel
from core.uploads import MaxSizeUploadHandler


def _owned_build(request, build_id):
    """`(workspace, build, None)` or `(None, None, error)`: the owner's own
    personal workspace first (403 `personal_only` for a firm), then the
    build through `for_actor()` inside it (404 otherwise)."""
    workspace, error = _owned_workspace(request)
    if error is not None:
        return None, None, error
    build = _build(request, build_id)
    if build is None or build.workspace_id != workspace.pk:
        return None, None, _not_found()
    return workspace, build, None


def _close(request):
    for part in request.FILES.values():
        part.close()


class FinishRequestView(APIView):
    """`POST builds/<id>/versions/<n>/finish` -> 201 `{finish}`."""

    permission_classes = _PERMISSIONS
    parser_classes = [MultiPartParser]

    def post(self, request, build_id, number):
        _workspace, build, error = _owned_build(request, build_id)
        if error is not None:
            return error
        if not build.versions.filter(number=number).exists():
            return _not_found()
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
        upload = request.FILES.get("snapshot")
        fields = {name: data.get(name) for name in ("style", "note", "size", "provider_class")}
        if upload is None or not isinstance(fields["style"], str):
            _close(request)
            return Response(
                {"detail": "One `snapshot` file part and a style.", "code": "invalid"},
                status=400,
            )
        try:
            raw = upload.read(references.max_upload_bytes() + 1)
        finally:
            _close(request)
        if len(raw) > references.max_upload_bytes():
            return _too_large()
        try:
            row = finish.request_finish(
                actor=request.user,
                build=build,
                version_number=number,
                channel=request_channel(request),
                snapshot=raw,
                style=fields["style"],
                note=fields["note"] or "",
                size=fields["size"] or None,
                provider_class=fields["provider_class"] or ProviderClass.LOCAL,
            )
        except services.WorkshopError as exc:
            return _error(exc)
        finally:
            del raw
        row = WorkshopFinish.objects.select_related("approval_request", "version").get(pk=row.pk)
        return Response({"finish": finish.finish_payload(row)}, status=status.HTTP_201_CREATED)


class FinishListView(APIView):
    """`GET builds/<id>/finishes`: newest first, with the live card/job state."""

    permission_classes = _PERMISSIONS

    def get(self, request, build_id):
        _workspace, build, error = _owned_build(request, build_id)
        if error is not None:
            return error
        rows = (
            WorkshopFinish.objects.for_actor(request.user)
            .filter(build=build)
            .select_related("approval_request", "version")
            .order_by("-created_at")[:50]
        )
        return Response(
            {
                "build": str(build.pk),
                "finishes": [
                    finish.finish_payload(row, execution)
                    for row, _state, execution in finish.live_states(rows)
                ],
                "options": finish.availability(),
            }
        )

"""The attachment API (Phase 22 branch 1, brief D10), under
`/api/v1/attachments`. Every route needs `?workspace=<id>`:

- `GET  /status`            limits, storage used, which models could answer
                            (`&personal_data=true`: in a personal conversation)
- `GET  ` / `GET /trash`    metadata, 50 a page (`?page=n`); no bytes, no text
- `POST `                   `multipart/form-data`, one `file` -> 201 metadata
- `GET  /<id>/image`        a picture's bytes (the trash list shows them too)
- `DELETE /<id>`            to the trash -> 204
- `POST /<id>/restore`      back from the trash -> 200 metadata
- `POST /<id>/to-knowledge` JSON `{title, sensitivity, confirm_cloud}`: a
                            document's text into the knowledge base -> 201
                            `{document_id}`

The doors: the owner's trusted web session (a PAT, node or voice credential
is refused by authentication, 401; an agent, a member or another user by the
permission classes, 403), then `services.require_access` (feature on,
personal workspace). Rows go through `for_actor()`; an id the owner may not
see is a 404. There is no permanent delete here: that is the gated
`purge_trash` (`attachment_ids`).

Upload size is checked three times: the declared Content-Length before
parsing, the bytes actually received (`MaxSizeUploadHandler`), and the type's
own limit in `services.add_upload`. A chunked body has no Content-Length:
Django's WSGI request then reads nothing of it, so it is a 400 (no `file`).

A PDF is read inside the request by a child process, for at most
ATTACHMENT_PDF_TIMEOUT_SECONDS and one at a time (409 `attachment_busy`).
"""

import uuid

from django.core.files.uploadhandler import MemoryFileUploadHandler, TemporaryFileUploadHandler
from django.http import HttpResponse
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_core import images
from attachments import services
from attachments.models import Attachment
from core.api_errors import service_error_response
from core.channels import request_channel
from core.negotiation import BinaryContentNegotiation
from core.owner_web import OwnerWebRequired
from core.permissions import IsOwner, IsWebChannel
from core.throttling import CreateScopedRateThrottle
from core.uploads import MaxSizeUploadHandler
from knowledge.models import KnowledgeDocument
from knowledge.services import KnowledgePermissionDenied, KnowledgeServiceError
from workspaces.models import Workspace

PAGE_SIZE = 50


def attachment_payload(row):
    """One attachment's metadata. `label` is the owner's file name: plain
    text for the owner's screen, never a prompt."""
    expires = services.expires_at(row)
    purge = services.purge_at(row)
    return {
        "id": str(row.pk),
        "kind": row.kind,
        "content_type": row.content_type,
        "label": row.label,
        "width": row.width,
        "height": row.height,
        "page_count": row.page_count,
        "char_count": row.char_count,
        "truncated": row.truncated,
        "size": row.size,
        "created_at": row.created_at.isoformat(),
        "attached_at": row.attached_at.isoformat() if row.attached_at else None,
        "deleted_at": row.deleted_at.isoformat() if row.deleted_at else None,
        "expires_at": expires.isoformat() if expires else None,
        "purge_at": purge.isoformat() if purge else None,
    }


class _AttachmentView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel, IsOwner]

    def initial(self, request, *args, **kwargs):
        """Authentication, permissions and throttles first, then the store's
        own door; `self.workspace` is the owner's workspace afterwards."""
        super().initial(request, *args, **kwargs)
        services.require_enabled()
        self.workspace = self._named_workspace(request)
        services.require_access(
            actor=request.user, workspace=self.workspace, channel=request_channel(request)
        )

    @staticmethod
    def _named_workspace(request):
        raw = request.query_params.get("workspace")
        if not raw:
            raise ValidationError({"workspace": ["This query parameter is required."]})
        try:
            workspace_id = uuid.UUID(raw)
        except ValueError:
            raise services.AttachmentNotFound() from None
        workspace = Workspace.objects.for_actor(request.user).filter(pk=workspace_id).first()
        if workspace is None:
            raise services.AttachmentNotFound()
        return workspace

    def handle_exception(self, exc):
        if isinstance(exc, services.AttachmentServiceError):
            response = service_error_response(exc, exc.status)
            if exc.reason:
                response.data["reason"] = exc.reason
        elif isinstance(exc, OwnerWebRequired):
            response = service_error_response(exc, status.HTTP_403_FORBIDDEN)
        elif isinstance(exc, KnowledgeServiceError):
            denied = isinstance(exc, KnowledgePermissionDenied)
            response = service_error_response(
                exc, status.HTTP_403_FORBIDDEN if denied else status.HTTP_400_BAD_REQUEST
            )
        else:
            return super().handle_exception(exc)
        response.exception = True
        return response

    def rows(self):
        """The owner's attachments, live and trashed, without the content."""
        return Attachment.all_objects.for_actor(
            self.request.user, workspace=self.workspace
        ).select_related("workspace")

    def row(self, attachment_id):
        row = self.rows().filter(pk=attachment_id).first()
        if row is None:
            raise services.AttachmentNotFound()
        return row

    def page(self, queryset):
        raw = self.request.query_params.get("page", "1")
        # isdecimal + a length limit: an absurd offset never reaches Postgres.
        if not (raw.isascii() and raw.isdecimal() and len(raw) <= 6 and int(raw) >= 1):
            raise ValidationError({"page": ["Invalid page."]})
        start = (int(raw) - 1) * PAGE_SIZE
        rows = list(queryset[start : start + PAGE_SIZE + 1])
        return Response(
            {
                "attachments": [attachment_payload(row) for row in rows[:PAGE_SIZE]],
                "page": int(raw),
                "has_next": len(rows) > PAGE_SIZE,
            }
        )


class AttachmentStatusView(_AttachmentView):
    def get(self, request):
        personal = request.query_params.get("personal_data") == "true"
        return Response(services.status_summary(self.workspace, personal_data=personal))


class AttachmentListView(_AttachmentView):
    parser_classes = [MultiPartParser]
    throttle_classes = [CreateScopedRateThrottle]
    throttle_scope = "cost"

    def get(self, request):
        live = self.rows().filter(deleted_at__isnull=True)
        return self.page(live.order_by("-created_at", "pk"))

    def post(self, request):
        data, name, declared_type = self._read_upload(request)
        row = services.add_upload(
            actor=request.user,
            workspace=self.workspace,
            channel=request_channel(request),
            data=data,
            filename=name,
            declared_type=declared_type,
        )
        return Response(attachment_payload(row), status=status.HTTP_201_CREATED)

    @staticmethod
    def _read_upload(request):
        """`(bytes, name, declared MIME type)` of the one `file` part."""
        limit = services.max_upload_bytes()
        try:
            declared = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            declared = 0
        if declared > services.max_request_bytes():
            raise services.AttachmentTooLarge()
        guard = MaxSizeUploadHandler(request, max_size=limit)
        request.upload_handlers = [
            guard,
            MemoryFileUploadHandler(request),
            TemporaryFileUploadHandler(request),
        ]
        request.data  # noqa: B018 -- parses the body (415 unless multipart)
        parts = [part for _, values in request.FILES.lists() for part in values]
        try:
            if guard.aborted:
                raise services.AttachmentTooLarge()
            upload = request.FILES.get("file")
            if upload is None or len(parts) != 1:
                raise ValidationError({"file": ["Send exactly one `file` part."]})
            # Before the content is read: a refused type costs nothing more.
            # Access was checked before this, in `initial()`.
            services.require_type(upload.name, upload.content_type)
            return upload.read(limit + 1), upload.name, upload.content_type
        finally:
            for part in parts:
                part.close()  # a spilled part is a temporary file: gone now


class AttachmentTrashListView(_AttachmentView):
    def get(self, request):
        trashed = self.rows().filter(deleted_at__isnull=False)
        return self.page(trashed.order_by("-deleted_at", "pk"))


class AttachmentDetailView(_AttachmentView):
    def delete(self, request, attachment_id):
        services.trash_attachment(
            attachment=self.row(attachment_id),
            actor=request.user,
            channel=request_channel(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class AttachmentRestoreView(_AttachmentView):
    def post(self, request, attachment_id):
        row = services.restore_attachment(
            attachment=self.row(attachment_id),
            actor=request.user,
            channel=request_channel(request),
        )
        return Response(attachment_payload(row))


class ToKnowledgeSerializer(serializers.Serializer):
    # The owner's title: never filled in from the attachment's label.
    title = serializers.CharField(max_length=255)
    sensitivity = serializers.ChoiceField(
        choices=KnowledgeDocument.Sensitivity.choices,
        default=KnowledgeDocument.Sensitivity.PRIVATE,
    )
    confirm_cloud = serializers.BooleanField(default=False)


class AttachmentToKnowledgeView(_AttachmentView):
    parser_classes = [JSONParser]
    # A document that is not private is embedded (cost-bearing).
    throttle_classes = [CreateScopedRateThrottle]
    throttle_scope = "cost"

    def post(self, request, attachment_id):
        row = self.row(attachment_id)
        serializer = ToKnowledgeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        document = services.save_to_knowledge(
            attachment=row,
            actor=request.user,
            channel=request_channel(request),
            **serializer.validated_data,
        )
        return Response({"document_id": str(document.pk)}, status=status.HTTP_201_CREATED)


class AttachmentImageView(_AttachmentView):
    content_negotiation_class = BinaryContentNegotiation

    def get(self, request, attachment_id):
        found = services.read_image(self.row(attachment_id))
        if found is None:
            raise services.AttachmentNotFound()
        data, info = found
        response = HttpResponse(data, content_type=info.content_type)
        response["Content-Length"] = str(len(data))
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        extension = "png" if info.content_type == images.PNG else "jpg"
        # A fixed name: the owner's label never goes into a header.
        response["Content-Disposition"] = f'inline; filename="attachment.{extension}"'
        return response

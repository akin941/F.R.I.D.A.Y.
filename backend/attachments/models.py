"""Chat attachments (Phase 22 D2, ADR-028 decision 2).

One `Attachment` is a picture (its sanitised bytes in `data`) or a document
(its extracted `text`; the uploaded file itself is not kept). Postgres is the
source of truth (ADR-005), nothing is written under MEDIA_ROOT.

`label` is the cleaned file name, shown to the owner only: it never enters a
prompt, an audit row, a log line or an approval card.

Trash (ADR-009): `deleted_at`; `objects` hides trashed rows, `all_objects`
reaches them. Both managers defer `data` and `text`: read them as attributes
of one row (`row.text` loads that column), never with `.only("text")`, which
Django resolves to nothing on a queryset that already defers the field. A
`select_related` from another model bypasses the managers and loads both.
"""

from django.conf import settings
from django.db import models

from core.db import LiveWorkspaceScopedManager, WorkspaceScopedManager, WorkspaceScopedModel
from core.models import TimestampedModel

CONTENT_FIELDS = ("data", "text")


class AttachmentManager(WorkspaceScopedManager):
    def get_queryset(self):
        return super().get_queryset().defer(*CONTENT_FIELDS)


class LiveAttachmentManager(LiveWorkspaceScopedManager):
    def get_queryset(self):
        return super().get_queryset().defer(*CONTENT_FIELDS)


class Attachment(WorkspaceScopedModel, TimestampedModel):
    class Kind(models.TextChoices):
        IMAGE = "image"
        DOCUMENT = "document"

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="attachments"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    content_type = models.CharField(max_length=40)
    data = models.BinaryField(null=True, blank=True)
    text = models.TextField(blank=True, default="")
    label = models.CharField(max_length=120, blank=True, default="")
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    char_count = models.PositiveIntegerField(null=True, blank=True)
    # The document's text was longer than ATTACHMENT_TEXT_MAX_CHARS.
    truncated = models.BooleanField(default=False)
    # Of the stored bytes (picture) or of the uploaded file (document).
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    # Null until a message first used it (`services.mark_attached`).
    attached_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = LiveAttachmentManager()
    all_objects = AttachmentManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["workspace", "-created_at"], name="attachment_ws_idx"),
            models.Index(fields=["deleted_at"], name="attachment_trash_idx"),
        ]

    def __repr__(self):
        return f"<Attachment {self.pk} {self.content_type}>"

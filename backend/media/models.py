"""Generated images (Phase 19 D7, ADR-023 decision 7).

- `ImageJob`: one approved `image_generate` card's run. Run **at most
  once**: only a `pending` row is claimed (`started_at` set in the same
  transaction); a `running` row whose worker was lost ends
  `unknown_outcome` and is never run again. `outcome` is a closed code.
- `GeneratedImage`: the stored image -- Postgres is the source of truth
  (ADR-005), the bytes live in a `BinaryField`; there is no file on disk,
  no `MEDIA_ROOT`. Every list or queryset that does not serve the bytes
  uses `.defer("image")`. Trash (ADR-009): `deleted_at`; the default
  manager hides trashed rows, `all_objects` reaches them for the trash
  list, restore and purge. An image not `kept` moves to the trash after
  `IMAGE_RETENTION_DAYS` (a trash move, never a delete).

- `ImageReference` (Phase 7b D10, ADR-027 decision 6): one sanitised
  reference picture (PNG/JPEG, `ai_core.images.sanitize_input`) an
  `image_generate` card may carry. Not listed in the media library; served
  only for the card. Counts toward `IMAGE_STORAGE_MAX_MB`. A job links to
  it with `SET_NULL` and keeps `reference_sha256`: jobs are never deleted
  and `GeneratedImage.job` is `PROTECT`, so a protecting link would make
  every used reference permanent.

Neither row carries the prompt text: it lives on the approval request's
payload, which the owner already sees (`prompt_sha256` binds the job to it).
"""

from decimal import Decimal

from django.conf import settings
from django.db import models

from core.db import LiveWorkspaceScopedManager, WorkspaceScopedManager, WorkspaceScopedModel
from core.models import TimestampedModel


class ImageReference(WorkspaceScopedModel, TimestampedModel):
    class Source(models.TextChoices):
        # The Workshop's studio finish (Phase 7b branch 5).
        WORKSHOP = "workshop"

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="image_references_created",
    )
    image = models.BinaryField()
    content_type = models.CharField(max_length=20)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    source = models.CharField(max_length=20, choices=Source.choices)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = LiveWorkspaceScopedManager()
    all_objects = WorkspaceScopedManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["workspace", "created_at"], name="media_ref_ws_idx"),
            models.Index(fields=["deleted_at"], name="media_ref_trash_idx"),
        ]

    def __repr__(self):
        return f"<ImageReference {self.pk} {self.content_type} {self.width}x{self.height}>"


class ImageJob(WorkspaceScopedModel, TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "pending"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        UNKNOWN_OUTCOME = "unknown_outcome"

    class ProviderClass(models.TextChoices):
        LOCAL = "local"
        ANY = "any"

    # A string FK: `media` never imports `approvals`.
    approval_request = models.OneToOneField(
        "approvals.ApprovalRequest",
        on_delete=models.CASCADE,
        related_name="image_job",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    outcome = models.CharField(max_length=40, blank=True, default="")
    size = models.CharField(max_length=16)
    provider_class = models.CharField(
        max_length=10, choices=ProviderClass.choices, default=ProviderClass.LOCAL
    )
    prompt_sha256 = models.CharField(max_length=64, blank=True, default="")
    provider = models.CharField(max_length=100, blank=True, default="")
    cost = models.DecimalField(max_digits=12, decimal_places=6, default=Decimal("0"))
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # Phase 7b D10: the card's reference picture. SET_NULL (see the module
    # docstring); the sha256 stays for the audit trail and the card.
    reference = models.ForeignKey(
        ImageReference,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="jobs",
    )
    reference_sha256 = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        indexes = [
            models.Index(fields=["status", "created_at"], name="media_job_status_idx"),
            models.Index(fields=["workspace", "created_at"], name="media_job_ws_idx"),
        ]

    def __repr__(self):
        return f"<ImageJob {self.pk} {self.status}>"


class GeneratedImage(WorkspaceScopedModel, TimestampedModel):
    job = models.ForeignKey(ImageJob, on_delete=models.PROTECT, related_name="images")
    image = models.BinaryField()
    content_type = models.CharField(max_length=20)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    provider = models.CharField(max_length=100, blank=True, default="")
    cost = models.DecimalField(max_digits=12, decimal_places=6, default=Decimal("0"))
    kept = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = LiveWorkspaceScopedManager()
    all_objects = WorkspaceScopedManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["workspace", "created_at"], name="media_image_ws_idx"),
            models.Index(fields=["deleted_at"], name="media_image_trash_idx"),
            models.Index(fields=["kept", "created_at"], name="media_image_expiry_idx"),
        ]

    def __repr__(self):
        return f"<GeneratedImage {self.pk} {self.content_type} {self.width}x{self.height}>"

"""Workshop data model (Phase 7 brief D2, ADR-026 decisions 7-9).

- `WorkshopBuild`: one design. Its row exists before its first model call
  (so every call, failed ones included, lands on its receipt); a build with
  no version yet is "unfinished". Trash (ADR-009): `deleted_at`; the
  default manager hides trashed rows, `all_objects` reaches them.
- `WorkshopVersion`: an immutable spec. `save()` refuses to update an
  existing row and its queryset offers no `update()`; a change or a revert
  is always a new row (`(build, number)` unique).
- `WorkshopCall`: one gateway call the owner asked for (classify, build,
  change; a build may start from a picture, Phase 7b D9) -- the receipt's
  key (`call_id` = the gateway call's ModelUsage rows). At most one call
  per workspace is in flight (`pending`/`running`): a partial unique
  constraint, not only a service check.
- `WorkshopReference` (Phase 7b D8): a picture the owner uploaded for a
  `build_from_image` call -- the sanitised bytes in Postgres (ADR-005),
  trash and retention like a build (ADR-009), following its build.
- `WorkshopFinish` (Phase 7b D11): one "Stüdyo fotoğrafı" request -- the
  link from a version to the gated `image_generate` card it proposed and the
  media reference picture that card carries. The pack keeps no copy of the
  card's state or of the photograph: both are read live from `media`.

Every row carries `workspace` (ADR-001); views reach them through
`for_actor()` in the owner's personal workspace only.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from core.db import (
    LiveWorkspaceScopedManager,
    WorkspaceScopedManager,
    WorkspaceScopedModel,
    WorkspaceScopedQuerySet,
)
from core.models import TimestampedModel

DEFAULT_TITLE = "Yeni yapı"


class ProviderClass(models.TextChoices):
    ANY = "any"
    LOCAL = "local"


class WorkshopBuild(WorkspaceScopedModel, TimestampedModel):
    title = models.CharField(max_length=80, default=DEFAULT_TITLE)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workshop_builds"
    )
    current_version = models.ForeignKey(
        "WorkshopVersion",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    on_shelf = models.BooleanField(default=False)
    provider_class = models.CharField(
        max_length=10, choices=ProviderClass.choices, default=ProviderClass.ANY
    )
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = LiveWorkspaceScopedManager()
    all_objects = WorkspaceScopedManager()

    class Meta:
        indexes = [
            models.Index(
                fields=["workspace", "on_shelf", "-updated_at"], name="workshop_build_shelf_idx"
            ),
            models.Index(fields=["deleted_at"], name="workshop_build_trash_idx"),
        ]

    def __repr__(self):
        return f"<WorkshopBuild {self.pk}>"


class ImmutableVersion(Exception):  # noqa: N818 -- the rule's name
    """A WorkshopVersion row is never changed after it is written."""


class WorkshopVersionQuerySet(WorkspaceScopedQuerySet):
    def update(self, **kwargs):
        raise ImmutableVersion("Workshop versions are immutable; create a new version.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ImmutableVersion("Workshop versions are immutable; create a new version.")


class WorkshopVersionManager(models.Manager.from_queryset(WorkshopVersionQuerySet)):
    pass


class WorkshopVersion(WorkspaceScopedModel, TimestampedModel):
    class Origin(models.TextChoices):
        BUILD = "build"
        CHANGE = "change"
        REVERT = "revert"

    build = models.ForeignKey(WorkshopBuild, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    spec = models.JSONField()
    spec_sha256 = models.CharField(max_length=64)
    origin = models.CharField(max_length=10, choices=Origin.choices)
    # The version this one derives its spec from: a change's base, a
    # revert's target. Null for a build's first version.
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # The owner's text (empty for a revert); never sent to an audit row.
    instruction = models.TextField(blank=True, default="")
    call = models.ForeignKey(
        "WorkshopCall", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    part_count = models.PositiveIntegerField()
    triangle_count = models.PositiveIntegerField()

    objects = WorkshopVersionManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["build", "number"], name="workshop_version_number")
        ]
        ordering = ["build", "number"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableVersion("Workshop versions are immutable; create a new version.")
        super().save(*args, **kwargs)

    def __repr__(self):
        return f"<WorkshopVersion {self.build_id} v{self.number}>"


class WorkshopCall(WorkspaceScopedModel, TimestampedModel):
    class Kind(models.TextChoices):
        CLASSIFY = "classify"
        BUILD = "build"
        CHANGE = "change"

    class Status(models.TextChoices):
        PENDING = "pending"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        INVALID_OUTPUT = "invalid_output"
        REFUSED = "refused"
        FAILED = "failed"

    class Classified(models.TextChoices):
        NEW = "new"
        CHANGE = "change"

    IN_FLIGHT = (Status.PENDING, Status.RUNNING)

    build = models.ForeignKey(WorkshopBuild, on_delete=models.CASCADE, related_name="calls")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    # A closed code (brief D8) and, for `workshop_invalid_output`, the D3
    # reason and the JSON path of the first problem -- never the value.
    error_code = models.CharField(max_length=40, blank=True, default="")
    error_reason = models.CharField(max_length=20, blank=True, default="")
    error_path = models.CharField(max_length=200, blank=True, default="")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workshop_calls"
    )
    request_id = models.CharField(max_length=64, blank=True, default="")
    call_id = models.UUIDField(null=True, blank=True)
    prompt_version = models.ForeignKey(
        "ai_core.PromptVersion", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    instruction = models.TextField(blank=True, default="")
    base_version = models.ForeignKey(
        WorkshopVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    result_version = models.ForeignKey(
        WorkshopVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    classified_as = models.CharField(
        max_length=10, choices=Classified.choices, blank=True, default=""
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # Branch 2a: the `classify` call an `auto` request's build/change call
    # follows (null otherwise), so the client polling the classify call
    # finds the call it led to.
    routed_by = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="follow_ups"
    )
    # Phase 7b D4: the voice draft the owner's `POST calls` named (a plain
    # UUID, no foreign key: drafts are swept a day after they are used).
    draft_id = models.UUIDField(null=True, blank=True)
    # Phase 7b D8/D9: the picture a `build_from_image` call used. The link
    # is SET_NULL (a purged picture leaves the call); the sha256 and whether
    # the owner let the picture go to a cloud model stay for the receipt.
    reference = models.ForeignKey(
        "WorkshopReference",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="calls",
    )
    reference_sha256 = models.CharField(max_length=64, blank=True, default="")
    reference_cloud_allowed = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=["call_id"], name="workshop_call_call_id_idx"),
            models.Index(fields=["workspace", "created_at"], name="workshop_call_ws_idx"),
            models.Index(fields=["status", "created_at"], name="workshop_call_status_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace"],
                condition=Q(status__in=["pending", "running"]),
                name="workshop_one_call_in_flight",
            )
        ]

    def __repr__(self):
        return f"<WorkshopCall {self.pk} {self.kind} {self.status}>"


class WorkshopDraft(WorkspaceScopedModel, TimestampedModel):
    """Phase 7b D4 (ADR-027 decision 2): what a voice turn asked the Workshop
    for, kept for the owner to open on `/workshop` -- a proposal, never a
    call. Created only by the `workshop.design` route's commit (after the
    ADR-015 cap kept the route), with the id the route's handler chose. The
    text is the transcript (untrusted: it can come from a television):
    stored and shown as text only, sent nowhere until the owner presses
    "Gönder", and then fenced like typed text.

    Live = not expired, not used, not dismissed. These are Friday's own
    short-lived proposals, not owner content: the minute sweep hard-deletes
    a draft one day after it stopped being live (retention, not an ADR-009
    owner delete; the words also stay in the conversation message)."""

    class Source(models.TextChoices):
        VOICE = "voice"
        NODE_VOICE = "node_voice"

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workshop_drafts"
    )
    text = models.TextField()
    source = models.CharField(max_length=12, choices=Source.choices)
    expires_at = models.DateTimeField()
    opened_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    dismissed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["workspace", "-created_at"], name="workshop_draft_ws_idx"),
            models.Index(fields=["expires_at"], name="workshop_draft_expiry_idx"),
        ]

    def __repr__(self):
        return f"<WorkshopDraft {self.pk}>"


class WorkshopReference(WorkspaceScopedModel, TimestampedModel):
    """Phase 7b D8 (ADR-027 decision 5): one picture the owner attached on
    `/workshop` -- a sketch, a photo, a floor plan. `image` holds the bytes
    AFTER `ai_core.images.sanitize_input` (metadata gone; PNG or JPEG only):
    Postgres is the source of truth (ADR-005), nothing is written under
    MEDIA_ROOT. Every non-serving queryset defers `image`.

    `provider_class` is the owner's per-picture choice at upload: `local`
    (the default -- a photo of a home is personal) or `any` ("Bu görsel
    bulut modeline gidebilir"). `build` is set when a call first uses the
    picture; an attached picture is trashed, restored and purged with its
    build; an unattached one moves to the trash after
    WORKSHOP_REFERENCE_UNATTACHED_HOURS. Trash: `deleted_at` (ADR-009)."""

    class Source(models.TextChoices):
        UPLOAD = "upload"
        # Phase 7b branch 5 ("Görseller'den seç"); the value exists now so
        # this table needs no migration later.
        MEDIA = "media"

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workshop_references"
    )
    image = models.BinaryField()
    content_type = models.CharField(max_length=20)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.UPLOAD)
    provider_class = models.CharField(
        max_length=10, choices=ProviderClass.choices, default=ProviderClass.LOCAL
    )
    build = models.ForeignKey(
        WorkshopBuild,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="references",
    )
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = LiveWorkspaceScopedManager()
    all_objects = WorkspaceScopedManager()

    class Meta:
        indexes = [
            models.Index(fields=["workspace", "-created_at"], name="workshop_ref_ws_idx"),
            models.Index(fields=["deleted_at"], name="workshop_ref_trash_idx"),
        ]

    def __repr__(self):
        return f"<WorkshopReference {self.pk}>"


class WorkshopFinish(WorkspaceScopedModel, TimestampedModel):
    """Phase 7b D11 (ADR-027 decision 6): a studio finish the owner asked for
    on one version. Created in the same transaction as the media reference
    (`media.services.store_reference`) and the `image_generate` card
    (`approvals.services.create_request`), so a refused card leaves neither
    row behind. The status shown is read live from the card and from
    `media.image_generate.describe_execution` -- never copied here. Goes with
    its build (CASCADE through the build and the version); the generated
    photograph is an ordinary media image (keep, trash, retention: ADR-023).
    The links to the card and the reference are SET_NULL (media purges a
    used reference after its retention; the sha256 stays here)."""

    class Style(models.TextChoices):
        STUDIO = "studio"
        MINIATURE = "miniature"

    build = models.ForeignKey(WorkshopBuild, on_delete=models.CASCADE, related_name="finishes")
    version = models.ForeignKey(WorkshopVersion, on_delete=models.CASCADE, related_name="finishes")
    style = models.CharField(max_length=12, choices=Style.choices)
    size = models.CharField(max_length=16)
    provider_class = models.CharField(
        max_length=10, choices=ProviderClass.choices, default=ProviderClass.LOCAL
    )
    approval_request = models.ForeignKey(
        "approvals.ApprovalRequest",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    reference = models.ForeignKey(
        "media.ImageReference",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    reference_sha256 = models.CharField(max_length=64, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workshop_finishes"
    )

    objects = WorkspaceScopedManager()

    class Meta:
        indexes = [
            models.Index(fields=["build", "-created_at"], name="workshop_finish_build_idx"),
        ]

    def __repr__(self):
        return f"<WorkshopFinish {self.pk}>"

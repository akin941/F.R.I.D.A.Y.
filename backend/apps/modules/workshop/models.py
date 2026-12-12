"""Workshop data model (Phase 7 brief D2, ADR-026 decisions 7-9).

- `WorkshopBuild`: one design. Its row exists before its first model call
  (so every call, failed ones included, lands on its receipt); a build with
  no version yet is "unfinished". Trash (ADR-009): `deleted_at`; the
  default manager hides trashed rows, `all_objects` reaches them.
- `WorkshopVersion`: an immutable spec. `save()` refuses to update an
  existing row and its queryset offers no `update()`; a change or a revert
  is always a new row (`(build, number)` unique).
- `WorkshopCall`: one gateway call the owner asked for (classify, build,
  change) -- the receipt's key (`call_id` = the gateway call's ModelUsage
  rows). At most one call per workspace is in flight (`pending`/`running`):
  a partial unique constraint, not only a service check.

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

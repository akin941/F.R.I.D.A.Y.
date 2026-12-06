"""Standing intents (Phase 18 D6, ADR-022 decision 5).

"Tell me when X happens": the owner names one `core.events` kind, an
optional subject (an opaque id from that kind's `subjects()` list; "" =
any) and an optional closed condition (`status=failed`). The intent is
**one-shot** and **TTL-bounded**; when a matching event commits, the
`intents` handler marks it `fired` (one indexed `update()`, nothing else)
and the `intents.fired` probe turns it into one notice through the
owner-enabled heartbeat. An intent never has an effect.

- Created only by the owner over the web (the `/journey` form or a chat
  draft card confirmed on the web); `save()` and `delete()` raise inside an
  unattended context ("cron cannot create cron": no flow, curator, learn
  job or proactive run creates or changes an intent).
- Trash (ADR-009): `deleted_at`; the default manager hides trashed rows,
  `all_objects` reaches them for the trash list, restore and purge.
- `label` is owner-confirmed text checked by `core.probes.validate_label`
  (it reaches a notice title). `subject_label` is the owning app's label at
  creation time, kept for display only: it may be client-supplied text (a
  node name set at pairing), so it is rendered as data on the web and never
  reaches a notice, a digest or a prompt.
"""

from django.conf import settings
from django.db import models

from core.db import LiveWorkspaceScopedManager, WorkspaceScopedManager, WorkspaceScopedModel
from core.models import TimestampedModel
from core.unattended import deny_if_unattended


class StandingIntent(WorkspaceScopedModel, TimestampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        FIRED = "fired"
        EXPIRED = "expired"
        CANCELLED = "cancelled"

    class Origin(models.TextChoices):
        # The `/journey` form (branch 6) or the API.
        FORM = "form"
        # A chat draft card the owner confirmed on the web.
        CHAT = "chat"

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    label = models.CharField(max_length=120)
    event_kind = models.CharField(max_length=80)
    subject = models.CharField(max_length=128, blank=True, default="")
    subject_label = models.CharField(max_length=120, blank=True, default="")
    condition = models.CharField(max_length=64, blank=True, default="")
    origin = models.CharField(max_length=10, choices=Origin.choices, default=Origin.FORM)
    # The chat draft's user message id (an opaque reference: `intents` never
    # imports `assistant`). Unique, so a draft is confirmed at most once.
    draft_ref = models.UUIDField(null=True, blank=True, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    expires_at = models.DateTimeField()
    fired_at = models.DateTimeField(null=True, blank=True)
    # The `core.events` event id that fired it (opaque; for the audit trail).
    fired_event_id = models.CharField(max_length=64, blank=True, default="")
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = LiveWorkspaceScopedManager()
    all_objects = WorkspaceScopedManager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # The event handler's one query.
            models.Index(fields=["workspace", "event_kind", "status"], name="intents_match_idx"),
            # The hourly expiry and the trash retention sweep.
            models.Index(fields=["status", "expires_at"], name="intents_expiry_idx"),
            models.Index(fields=["deleted_at"], name="intents_trash_idx"),
            # The probe and the per-workspace flood guard.
            models.Index(fields=["workspace", "fired_at"], name="intents_fired_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(status="fired") | models.Q(fired_at__isnull=False),
                name="intents_fired_has_time",
            ),
        ]

    def save(self, *args, **kwargs):
        deny_if_unattended("intent_write")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        deny_if_unattended("intent_write")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return self.label

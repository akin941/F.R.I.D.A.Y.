"""Phase 17 D8: the execution record of an approved `code_run` card.

String FK label for `approvals.ApprovalRequest`: `sandbox` must not import
`approvals` (one-way, import-linter)."""

from django.db import models

from core.db import WorkspaceScopedModel
from core.models import TimestampedModel


class CodeRun(WorkspaceScopedModel, TimestampedModel):
    """One approved `code_run` card's run (`sandbox.code_run`). Run **at
    most once**: only a `pending` row is claimed (`started_at` set in the
    same transaction); a `running` row whose worker was lost ends
    `unknown_outcome` and is never run again -- a new attempt is a new card
    and a new decision. `outcome` is a closed code; `stdout`/`stderr` are
    the job's own output, at most 16 KB each, shown to the owner on the card
    only -- never to a model, never in an audit row."""

    class Status(models.TextChoices):
        PENDING = "pending"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        UNKNOWN_OUTCOME = "unknown_outcome"

    approval_request = models.OneToOneField(
        "approvals.ApprovalRequest",
        on_delete=models.CASCADE,
        related_name="code_run",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    outcome = models.CharField(max_length=40, blank=True, default="")
    exit_code = models.IntegerField(null=True, blank=True)
    stdout = models.TextField(blank=True, default="")
    stderr = models.TextField(blank=True, default="")
    stdout_truncated = models.BooleanField(default=False)
    stderr_truncated = models.BooleanField(default=False)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    code_sha256 = models.CharField(max_length=64, blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "created_at"])]

    def __repr__(self):
        return f"<CodeRun {self.pk} {self.status}>"

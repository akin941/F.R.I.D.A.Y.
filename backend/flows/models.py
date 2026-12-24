"""Flows (Phase 14 D2, ADR-019 Proposed).

- `Flow`: an owner-authored automation in one workspace.
- `FlowVersion`: an immutable definition (JSON + sha256). Only `status`,
  `approved_by` and `approved_at` may change after creation (branch 2
  approves versions; branch 1 runs drafts manually, attended).
- `FlowRun`: one execution of one version.
- `FlowStepRun`: one step (or one `foreach` iteration's step) of a run;
  its output is scrubbed and bounded before it is stored.
"""

from django.conf import settings
from django.db import models

from core.db import LiveWorkspaceScopedManager, WorkspaceScopedManager, WorkspaceScopedModel
from core.models import TimestampedModel


class Flow(WorkspaceScopedModel, TimestampedModel):
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=500, blank=True, default="")
    enabled = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # Branch 3: the next scheduled start of the approved version (None when
    # its trigger is not a schedule), advanced by the beat before each run.
    next_run_at = models.DateTimeField(null=True, blank=True)
    # Branch 3 (ADR-019 decision 10): the webhook secret, Fernet-encrypted
    # with FRIDAY_CREDENTIAL_KEY; shown to the owner once, never returned.
    webhook_secret = models.TextField(blank=True, default="")
    webhook_secret_set_at = models.DateTimeField(null=True, blank=True)
    # ADR-009: deleting moves the flow to the trash (reversible); the daily
    # prune purges it TRASH_RETENTION_DAYS later. The default manager hides
    # trashed rows, so no list, trigger or webhook ever sees one.
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # Phase 20 D3 (ADR-024 decision 2): the approved version's trigger,
    # denormalised so the event subscriber and the claims match with one
    # indexed query. Written only by `flows.triggers.sync_trigger` (and the
    # schedule claim, which advances `next_run_at` of its own kind): all
    # empty when the flow has no approved version, is off or is trashed.
    trigger_kind = models.CharField(max_length=10, blank=True, default="")
    trigger_event = models.CharField(max_length=80, blank=True, default="")
    trigger_subject = models.CharField(max_length=128, blank=True, default="")
    trigger_condition = models.CharField(max_length=80, blank=True, default="")
    # Phase 20 D4 (ADR-024 decision 4): the owner's error flow -- a flow of
    # the same workspace whose approved version has the `error` trigger,
    # fired when an unattended run of this flow ends `failed`. Set only by
    # `services.update_flow` (owner, web); a purged target clears it.
    error_flow = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = LiveWorkspaceScopedManager()
    all_objects = WorkspaceScopedManager()

    class Meta:
        indexes = [
            models.Index(fields=["workspace", "-created_at"]),
            models.Index(fields=["trigger_kind", "enabled", "next_run_at"]),
            models.Index(fields=["workspace", "trigger_event"]),
        ]


class FlowVersionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        allowed = set(FlowVersion.MUTABLE_FIELDS) | {"updated_at"}
        # The allowlist is set only together with the approval transition.
        if kwargs.get("status") == FlowVersion.Status.APPROVED:
            allowed.add("effect_allowlist")
        if set(kwargs) - allowed:
            raise ValueError("A flow version's definition is immutable.")
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        if set(fields) - FlowVersion.MUTABLE_FIELDS - {"updated_at"}:
            raise ValueError("A flow version's definition is immutable.")
        return super().bulk_update(objs, fields, *args, **kwargs)


class FlowVersion(TimestampedModel):
    """No `workspace_id` of its own: a version is reached only through its
    flow (`Flow.objects.for_actor()`), and the views never query versions
    or step runs directly."""

    class Status(models.TextChoices):
        DRAFT = "draft"
        APPROVED = "approved"
        RETIRED = "retired"

    flow = models.ForeignKey(Flow, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    definition = models.JSONField()
    sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    # ADR-019 decision 2 (branch 2): the effect allowlist computed at
    # approval. Empty for a draft.
    effect_allowlist = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    objects = FlowVersionQuerySet.as_manager()

    # `effect_allowlist` is not editable after creation; branch 2's
    # approval transition is the one place allowed to set it, together
    # with `status`.
    MUTABLE_FIELDS = frozenset({"status", "approved_by", "approved_at"})

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["flow", "number"], name="flow_version_number_unique")
        ]
        ordering = ["-number"]

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if not self._state.adding and (
            update_fields is None or set(update_fields) - self.MUTABLE_FIELDS
        ):
            raise ValueError("A flow version's definition is immutable.")
        super().save(*args, **kwargs)


class FlowRun(WorkspaceScopedModel, TimestampedModel):
    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        WAITING = "waiting"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        CANCELLED = "cancelled"

    TERMINAL = frozenset({Status.SUCCEEDED, Status.FAILED, Status.CANCELLED})

    class TriggerKind(models.TextChoices):
        MANUAL = "manual"
        # Unattended (ADR-019): only from an approved version. Branch 3
        # wires the triggers; 2b runs them through
        # `services.start_unattended_run`.
        SCHEDULE = "schedule"
        WEBHOOK = "webhook"
        EVENT = "event"
        # Phase 20 D4: fired by another flow's unattended failure.
        ERROR = "error"
        # Phase 20 D5: new items seen by a poll of a flow read.
        POLL = "poll"
        # Phase 21 D2/D5 (ADR-025 decision 1): a child run of a caller's
        # `subflow` step. Created only by `flows.subflows.start_child`.
        SUBFLOW = "subflow"

    ATTENDED_TRIGGERS = frozenset({TriggerKind.MANUAL})

    flow = models.ForeignKey(Flow, on_delete=models.CASCADE, related_name="runs")
    version = models.ForeignKey(FlowVersion, on_delete=models.PROTECT, related_name="runs")
    trigger_kind = models.CharField(max_length=10, choices=TriggerKind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    error_code = models.CharField(max_length=32, blank=True, default="")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # The run's input object (manual runs: the owner's JSON, <= 8 KB).
    input = models.JSONField(default=dict, blank=True)
    # The `notify` steps' rendered texts, in order (bounded, scrubbed).
    messages = models.JSONField(default=list, blank=True)
    step_count = models.PositiveIntegerField(default=0)
    # Branch 2c: a run waiting on an approval card. `state` holds what a
    # resume needs (the steps' outputs so far, the next top-level index,
    # counters); `waiting_request_id` the card it waits on.
    state = models.JSONField(default=dict, blank=True)
    waiting_request_id = models.UUIDField(null=True, blank=True, db_index=True)
    # Phase 20 D3: how many event links led to this run (0 for manual,
    # schedule and webhook runs; an event run is its source's depth + 1,
    # never above FLOWS_EVENT_MAX_DEPTH; an error run may be one above it,
    # since error rows are exempt from the depth cap and never chain).
    trigger_depth = models.PositiveSmallIntegerField(default=0)
    # Phase 21 D5 (ADR-025 decision 1): a subflow child's caller run (same
    # workspace, enforced by `flows.subflows.start_child`). `subflow` holds
    # the child's `{parent_step, budget_in, budget_out, result,
    # result_truncated}`; the terminal write merges into it, never replaces.
    parent_run = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subflow_runs",
    )
    subflow = models.JSONField(default=dict, blank=True)
    # When the current segment started: set by the first claim and by every
    # resume claim (a card or a returned child), so the stuck-run reaper
    # measures the segment, not the wait. While a run is `waiting` it holds
    # the park time (both parks stamp it), which the subflow staleness
    # checks measure from. `started_at` stays the first start (the trusted
    # `now` template root is built from it).
    segment_started_at = models.DateTimeField(null=True, blank=True)
    # The tick's last re-publish of this run's lost dispatch (a queued
    # child's `execute_run`, a waiting parent's `resume_parent`): claimed
    # with a conditional UPDATE, at most once per 5 minutes per run.
    republished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["workspace", "-created_at"]),
            models.Index(fields=["flow", "-created_at"]),
        ]


class FlowStepRun(TimestampedModel):
    """Reached only through its run (`FlowRun.objects.for_actor()`)."""

    class Status(models.TextChoices):
        SUCCEEDED = "succeeded"
        SKIPPED = "skipped"
        FAILED = "failed"

    run = models.ForeignKey(FlowRun, on_delete=models.CASCADE, related_name="steps")
    step_id = models.CharField(max_length=32)
    # Where the step ran: its id, or `loop[2].inner` inside a foreach.
    path = models.CharField(max_length=200)
    kind = models.CharField(max_length=12)
    position = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices)
    attempt = models.PositiveSmallIntegerField(default=1)
    output = models.JSONField(null=True, blank=True)
    output_truncated = models.BooleanField(default=False)
    error_code = models.CharField(max_length=32, blank=True, default="")
    duration_ms = models.PositiveIntegerField(default=0)
    # Phase 20 D3: the card an `approval` step created (written with its
    # output), so the trigger drain can tell "this flow's own card" with an
    # indexed lookup (the `self_card` drop).
    request_id = models.UUIDField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["position"]


class FlowTriggerQueue(WorkspaceScopedModel, TimestampedModel):
    """Phase 20 D3/D4 (ADR-024 decisions 2-4): one pending start of an
    event-triggered flow or of an error flow. Written by the `core.events`
    subscriber (one bulk insert) and by a run's terminal write
    (`flows.run_finished` and error rows, in its own transaction); drained
    by the tick, which alone starts the run. Unique `(flow, source_key)`:
    a redelivered event or a re-run terminal path inserts nothing twice.
    `input` is ids and closed tokens only."""

    class Kind(models.TextChoices):
        EVENT = "event"
        # Phase 20 D4: an error flow's start (`error:<failed run id>`).
        ERROR = "error"

    class Status(models.TextChoices):
        PENDING = "pending"
        STARTED = "started"
        DROPPED = "dropped"

    flow = models.ForeignKey(Flow, on_delete=models.CASCADE, related_name="trigger_rows")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.EVENT)
    # `event:<Event.id>` (subscriber), `run:<source run id>` (in-process
    # `flows.run_finished`) or `error:<failed run id>` (an error flow).
    source_key = models.CharField(max_length=80)
    input = models.JSONField(default=dict, blank=True)
    depth = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    drop_code = models.CharField(max_length=32, blank=True, default="")
    run = models.OneToOneField(
        FlowRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="trigger_row"
    )

    objects = WorkspaceScopedManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["flow", "source_key"], name="flow_trigger_queue_source_unique"
            )
        ]
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["workspace", "status"]),
        ]


class FlowPollState(WorkspaceScopedModel, TimestampedModel):
    """Phase 20 D5 (ADR-024 decision 5): what a poll-triggered flow has
    already seen. One row per flow, created by a successful baseline; a
    failed first poll leaves none, except a rate-limited one (Phase 21 D7),
    which leaves an unbaselined row (`source_sha256=""`, nothing seen) that
    only records the deferral. `seen` holds item-key **digests**
    (`sha256(source_sha256 + key)[:32]`), oldest first, capped at
    `FLOWS_POLL_SEEN_MAX` -- never item content. `source_sha256` is the
    sha256 of the canonical `{tool, args}`: a change re-baselines. Read and
    written by `flows.polling` under `select_for_update(nowait=True)`;
    views reach it only through its flow (`for_actor()`)."""

    flow = models.OneToOneField(Flow, on_delete=models.CASCADE, related_name="poll_state")
    source_sha256 = models.CharField(max_length=64)
    seen = models.JSONField(default=list, blank=True)
    baselined_at = models.DateTimeField(null=True, blank=True)
    last_polled_at = models.DateTimeField(null=True, blank=True)
    # A closed code (`flows.polling.OUTCOMES`); never text.
    last_outcome = models.CharField(max_length=32, blank=True, default="")
    # Consecutive failed polls (reset by any successful read).
    failures = models.PositiveIntegerField(default=0)

    objects = WorkspaceScopedManager()

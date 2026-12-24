"""Channel accounts, paired peers, pairing requests and the inbound dedupe
log (Phase 16 D1/D2, ADR-020 Proposed).

Every row is workspace-scoped (ADR-001) and lives in a personal workspace
only: the service layer refuses any other workspace type. External ids are
stored here (the database is the owner's own), never in an audit row or a
log line -- those carry a salted sha256 prefix (`channels.audit.peer_hash`).
"""

from django.conf import settings
from django.db import models

from channels.kinds import KINDS, PAIRING_REPLY, PAIRING_SILENT
from core.db import WorkspaceScopedModel
from core.models import TimestampedModel


class ChannelAccount(WorkspaceScopedModel, TimestampedModel):
    """One chat account Friday listens on (dials out to) for a workspace:
    at most one per kind. Secrets live in the credential vault under the
    kind's `channel_<kind>` stub manifest, never here."""

    Kind = models.TextChoices("Kind", [(k.upper(), k) for k in KINDS])

    class PairingMode(models.TextChoices):
        REPLY = PAIRING_REPLY
        SILENT = PAIRING_SILENT

    kind = models.CharField(max_length=20, choices=Kind.choices)
    enabled = models.BooleanField(default=False)
    # The owner's flag: False (default) = empty-context turns (D1), True =
    # the turn sees the workspace's memory and knowledge like today's
    # Telegram. Flipped only over the web, audited.
    personal = models.BooleanField(default=False)
    pairing_mode = models.CharField(max_length=10, choices=PairingMode.choices)
    # Poll cursor / IMAP UID / non-secret connection facts. Never a secret.
    state = models.JSONField(default=dict, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    # A closed code (`auth_failed`, `timeout`, ...), never provider text.
    last_error = models.CharField(max_length=40, blank=True, default="")
    pairing_locked_until = models.DateTimeField(null=True, blank=True)
    # Wrong codes typed by the owner since the last success or lock (D2).
    pairing_failed_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "kind"], name="unique_channel_kind")
        ]

    def __str__(self):
        return f"{self.kind} channel ({self.workspace_id})"


class ChannelPeer(WorkspaceScopedModel, TimestampedModel):
    """A sender the owner paired. `external_id` is the provider's immutable
    id (Telegram chat id, Discord user id, Slack `team:user`, Signal UUID,
    lowercased email address); a reply goes to it and nowhere else. A
    revoked peer is silenced; its Conversation stays (ADR-009)."""

    account = models.ForeignKey(ChannelAccount, on_delete=models.CASCADE, related_name="peers")
    external_id = models.CharField(max_length=320)
    display = models.CharField(max_length=64, blank=True, default="")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    conversation = models.ForeignKey(
        "assistant.Conversation", on_delete=models.PROTECT, related_name="+"
    )
    paired_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "external_id"], name="unique_channel_peer_per_account"
            )
        ]

    def __str__(self):
        return f"peer {self.pk} ({self.account_id})"


class PairingRequest(WorkspaceScopedModel, TimestampedModel):
    """An unknown direct sender asking to be paired (D2). The code is 8
    characters of an unambiguous alphabet; only its sha256 is kept, except
    on a `silent` account, where the web must show it to the owner
    (`code_display`, cleared on decision) -- the code is hygiene, not a
    secret against the database."""

    class Status(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        DENIED = "denied"
        EXPIRED = "expired"

    account = models.ForeignKey(
        ChannelAccount, on_delete=models.CASCADE, related_name="pairing_requests"
    )
    external_id = models.CharField(max_length=320)
    display = models.CharField(max_length=64, blank=True, default="")
    code_hash = models.CharField(max_length=64)
    code_display = models.CharField(max_length=9, blank=True, default="")
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_at = models.DateTimeField(null=True, blank=True)
    # Email (D6): wrong codes mailed for this request; the fifth expires it.
    failed_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["account", "status", "created_at"])]

    def __str__(self):
        return f"pairing request {self.pk} ({self.status})"


class InboundMessage(WorkspaceScopedModel, TimestampedModel):
    """The dedupe row an adapter inserts before it enqueues the turn (D1,
    N3). `(account, message_id)` is DB-unique, so a redelivered message is
    dropped. The envelope waits here (`pending`) so a crash between commit
    and enqueue loses nothing (the sweep re-enqueues it); the text is
    cleared once the turn is processed, and the row is deleted after 7
    days."""

    class Outcome(models.TextChoices):
        PENDING = "pending"
        ANSWERED = "answered"
        NOT_DIRECT = "not_direct"
        PAIRING = "pairing"
        # A chat command (Telegram `/link <code>`) answered instead of a turn.
        COMMAND = "command"
        UNKNOWN_SENDER = "unknown_sender"
        REVOKED = "revoked"
        DISABLED = "disabled"
        INELIGIBLE = "ineligible"
        RATE_LIMITED = "rate_limited"
        EMPTY = "empty"
        FAILED = "failed"

    account = models.ForeignKey(ChannelAccount, on_delete=models.CASCADE, related_name="inbound")
    message_id = models.CharField(max_length=255)
    external_id = models.CharField(max_length=320)
    display = models.CharField(max_length=64, blank=True, default="")
    text = models.TextField(blank=True, default="")
    subject = models.CharField(max_length=255, blank=True, default="")
    is_direct = models.BooleanField(default=True)
    received_at = models.DateTimeField()
    outcome = models.CharField(max_length=20, choices=Outcome.choices, default=Outcome.PENDING)
    # Set when a worker claims the row; a claim older than the sweep's
    # window counts as crashed and the row is re-enqueued (N3).
    claimed_at = models.DateTimeField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "message_id"], name="unique_inbound_message_per_account"
            )
        ]
        indexes = [models.Index(fields=["outcome", "received_at"])]

    def __str__(self):
        return f"inbound {self.pk} ({self.outcome})"


class ChannelSend(WorkspaceScopedModel, TimestampedModel):
    """The execution record of one approved `channel_send` card (Phase 16
    D7, ADR-020 decision 4): a message Friday **starts itself** on a
    channel, sent only after the owner approved it over the web. Like a
    connector write it is **never retried**: only a `pending` row is ever
    claimed; a `running` row whose worker was lost ends `unknown_outcome`.
    A new attempt is a new card and a new decision.

    Holds no message text (it stays on the approval's snapshot) and no
    external id (the peer row has it); `error_code` is a closed token."""

    class Status(models.TextChoices):
        PENDING = "pending"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        UNKNOWN_OUTCOME = "unknown_outcome"

    TERMINAL = frozenset({Status.SUCCEEDED, Status.FAILED, Status.UNKNOWN_OUTCOME})

    approval_request = models.OneToOneField(
        "approvals.ApprovalRequest", on_delete=models.CASCADE, related_name="channel_send"
    )
    peer = models.ForeignKey(
        ChannelPeer, null=True, blank=True, on_delete=models.SET_NULL, related_name="sends"
    )
    kind = models.CharField(max_length=20)
    length = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    # A closed token (`peer_unavailable`, `rate_limited`, an adapter's
    # `SendFailed` code, ...), never provider or exception text.
    error_code = models.CharField(max_length=40, blank=True, default="")
    # Set in the same transaction that claims the row: the moment the one
    # send may start. Counted by the per-peer daily cap.
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["peer", "started_at"]),
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self):
        return f"channel send {self.pk} ({self.status})"

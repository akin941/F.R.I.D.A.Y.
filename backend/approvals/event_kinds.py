"""The `approvals.decided` event kind (Phase 18 D5, `core.events`).

Emitted inside the transaction that moves a request out of `pending`:
`approve_request` / `reject_request`, the decision-time expiry backstop,
`revoke_request` and the expiry sweep (subject: the request id; attrs
`decision` = approved / rejected / expired -- a revoke is stored as
`expired` and reported so). Never the payload or the tool's arguments.
The subject candidates are the workspace's pending cards the actor may
see, labelled with a Friday template over the tool's code name (the
`approvals.pending` probe's rule).
"""

import uuid

from approvals.models import ApprovalRequest
from approvals.probes import tool_label
from core import events

DECIDED = "approvals.decided"
DECISIONS = frozenset({"approved", "rejected", "expired"})


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def subjects(workspace, actor):
    rows = (
        ApprovalRequest.objects.for_actor(actor, workspace=workspace)
        .filter(status=ApprovalRequest.Status.PENDING)
        .order_by("-created_at", "-id")
        .values_list("id", "tool_name")[: events.MAX_SUBJECTS]
    )
    return [(str(pk), tool_label(tool_name)) for pk, tool_name in rows]


def validate(workspace, actor, subject):
    pk = _uuid(subject)
    if pk is None:
        return False
    return ApprovalRequest.objects.for_actor(actor, workspace=workspace).filter(pk=pk).exists()


KIND = events.EventKind(
    name=DECIDED,
    owner_app="approvals",
    subjects=subjects,
    validate=validate,
    attrs={"decision": DECISIONS},
    conditions=tuple(f"decision={d}" for d in sorted(DECISIONS)),
)


def emit_decided(approval_request):
    """`approval_request.status` is already the new, terminal status."""
    events.emit(
        DECIDED,
        workspace_id=approval_request.workspace_id,
        subject=approval_request.pk,
        attrs={"decision": str(approval_request.status)},
    )


def register():
    events.register_kind(KIND)

"""Resume a waiting flow run when its approval card is decided (Phase 14
branch 2c, ADR-019 decision 4). `flows` may import `approvals`; `approvals`
never knows about `flows` -- the same one-way receiver pattern as
`harness/signals.py`. Connected in `flows.apps.FlowsConfig.ready()`."""

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from approvals.models import ApprovalRequest

DECISIONS = {
    ApprovalRequest.Status.APPROVED: "approved",
    ApprovalRequest.Status.REJECTED: "rejected",
    ApprovalRequest.Status.EXPIRED: "expired",
}


@receiver(post_save, sender=ApprovalRequest)
def _resume_flow_on_decision(sender, instance, **kwargs):  # noqa: ARG001
    if instance.origin != ApprovalRequest.Origin.FLOW:
        return
    decision = DECISIONS.get(instance.status)
    if decision is None:
        return
    request_id = str(instance.pk)

    def dispatch():
        from flows.tasks import resume_run

        try:
            resume_run.delay(request_id, decision)
        except Exception:  # noqa: BLE001 -- the run stays waiting; the card is decided
            pass

    transaction.on_commit(dispatch)

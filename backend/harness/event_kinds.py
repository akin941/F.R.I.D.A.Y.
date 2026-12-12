"""The `harness.implementation_finished` event kind (Phase 18 D5,
`core.events`).

Emitted inside the transaction of every write that moves a
`HarnessImplementationJob` into a terminal status (succeeded / failed /
cancelled: the push finalizers, the implementation failure path, the
review and gate failures, an owner cancel and the recovery sweeps), right
after the locked row is saved -- each of those writes is fenced on the
previous status, so a job emits once. Subject: the job id; attrs `status`.
Never the goal, the transcript, the diff or the failure text. The subject
candidates are the workspace's not-yet-finished jobs the actor may see,
labelled with a Friday template over the repo's name (the
`harness.waiting_gates` probe's rule).
"""

import uuid

from core import events, probes
from harness.models import HarnessImplementationJob

IMPLEMENTATION_FINISHED = "harness.implementation_finished"
_TERMINAL = (
    HarnessImplementationJob.Status.SUCCEEDED,
    HarnessImplementationJob.Status.FAILED,
    HarnessImplementationJob.Status.CANCELLED,
)
STATUSES = frozenset(str(s) for s in _TERMINAL)


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def subjects(workspace, actor):
    rows = (
        HarnessImplementationJob.objects.for_actor(actor, workspace=workspace)
        .exclude(status__in=_TERMINAL)
        .order_by("-created_at", "-id")
        .values_list("id", "repo__name")[: events.MAX_SUBJECTS]
    )
    return [
        (str(pk), probes.safe_label(repo_name, "depo", prefix="Uygulama: "))
        for pk, repo_name in rows
    ]


def validate(workspace, actor, subject):
    pk = _uuid(subject)
    if pk is None:
        return False
    return (
        HarnessImplementationJob.objects.for_actor(actor, workspace=workspace)
        .filter(pk=pk)
        .exists()
    )


KIND = events.EventKind(
    name=IMPLEMENTATION_FINISHED,
    owner_app="harness",
    subjects=subjects,
    validate=validate,
    attrs={"status": STATUSES},
    conditions=tuple(f"status={s}" for s in sorted(STATUSES)),
)


def emit_implementation_finished(job):
    """`job.status` is already the new, terminal status (saved in the
    caller's open transaction)."""
    events.emit(
        IMPLEMENTATION_FINISHED,
        workspace_id=job.workspace_id,
        subject=job.pk,
        attrs={"status": str(job.status)},
    )


def register():
    events.register_kind(KIND)

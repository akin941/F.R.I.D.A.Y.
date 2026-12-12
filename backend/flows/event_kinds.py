"""The `flows.run_finished` event kind (Phase 18 D5, `core.events`).

Emitted once per run, inside the transaction of the write that made the
run terminal (the engine's run end, a pre-start failure, the stuck-run
reaper, a lost dispatch, an owner cancel) and only when that write changed
the row. Subject: the **flow** id (a standing intent watches "this flow",
not one run); attrs `status` = succeeded / failed / cancelled. Never the
run's input, step outputs or messages. The subject candidates are the
workspace's live flows the actor may see, labelled with the flow's own
(owner-authored) name.

Flow event triggers (Phase 20 D3, ADR-024 decision 2) are in
`flows.triggers`: this kind is enqueued in-process by the terminal write
(`triggers.run_terminal`, which also emits it), never through the
`core.events` subscriber.
"""

import uuid

from core import events, probes
from flows.models import Flow, FlowRun

RUN_FINISHED = "flows.run_finished"
STATUSES = frozenset({FlowRun.Status.SUCCEEDED, FlowRun.Status.FAILED, FlowRun.Status.CANCELLED})
_STATUS_TOKENS = frozenset(str(s) for s in STATUSES)


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def subjects(workspace, actor):
    rows = (
        Flow.objects.for_actor(actor, workspace=workspace)
        .order_by("name", "id")
        .values_list("id", "name")[: events.MAX_SUBJECTS]
    )
    return [(str(pk), probes.safe_label(name, "akış")) for pk, name in rows]


def validate(workspace, actor, subject):
    pk = _uuid(subject)
    if pk is None:
        return False
    return Flow.objects.for_actor(actor, workspace=workspace).filter(pk=pk).exists()


KIND = events.EventKind(
    name=RUN_FINISHED,
    owner_app="flows",
    subjects=subjects,
    validate=validate,
    attrs={"status": _STATUS_TOKENS},
    conditions=tuple(f"status={s}" for s in sorted(_STATUS_TOKENS)),
)


def emit_run_finished(*, workspace_id, flow_id, status):
    events.emit(
        RUN_FINISHED,
        workspace_id=workspace_id,
        subject=flow_id,
        attrs={"status": str(status)},
    )


def register():
    events.register_kind(KIND)

"""The `tasks.completed` event kind (Phase 18 D5, `core.events`).

Emitted by `tasks.services.complete_task` inside its transaction (subject:
the task id; no attrs -- never the title). The subject candidates are the
actor's open tasks in the workspace (`for_actor()`), labelled with the
task's own title through `core.probes.safe_label`.
"""

import uuid

from core import events, probes
from tasks.models import Task

COMPLETED = "tasks.completed"


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def subjects(workspace, actor):
    rows = (
        Task.objects.for_actor(actor, workspace=workspace)
        .filter(status=Task.Status.OPEN)
        .order_by("due_date", "-created_at", "id")
        .values_list("id", "title")[: events.MAX_SUBJECTS]
    )
    return [(str(pk), probes.safe_label(title, "görev")) for pk, title in rows]


def validate(workspace, actor, subject):
    pk = _uuid(subject)
    if pk is None:
        return False
    return Task.objects.for_actor(actor, workspace=workspace).filter(pk=pk).exists()


KIND = events.EventKind(
    name=COMPLETED,
    owner_app="tasks",
    subjects=subjects,
    validate=validate,
)


def emit_completed(task):
    events.emit(COMPLETED, workspace_id=task.workspace_id, subject=task.pk)


def register():
    events.register_kind(KIND)

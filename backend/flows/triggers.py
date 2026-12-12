"""Event triggers (Phase 20 D3, ADR-024 decisions 2-3).

A flow's approved version may name `{"kind": "event", "event": "<kind>",
"subject": "<opaque id>" | "", "condition": "" | "<attr>=<value>"}`.
Untrusted data may steer *when* an approved flow runs, never *which*
effects it has: matching events only enqueue a `FlowTriggerQueue` row, and
the tick (outside any unattended context) starts the approved version
through `services.start_unattended_run` -- a run never starts a run.

- **Match columns, one writer.** `sync_trigger(flow)` is the only writer
  of `Flow.trigger_kind/_event/_subject/_condition` and `next_run_at`
  (besides the claims, which advance `next_run_at` of their own kind only:
  `services.run_due_schedules` schedule rows, `polling.run_due_polls` poll
  rows). A structural test pins it.
- **Subscriber** (`on_event`, every kind in `SUBSCRIBED_KINDS`): one
  indexed SELECT of matching flows (with the workspace's pending count as
  a subquery) and one `bulk_create(ignore_conflicts=True)`. It starts
  nothing, dispatches nothing, calls no model and touches no guarded
  service. Delivery is **at most once** (an in-process on-commit dispatch).
- **`flows.run_finished`** is not subscribed: every terminal write calls
  `run_terminal`, which emits the event and enqueues the watching flows in
  the same transaction (**exactly once**, exact depth). The source flow is
  always excluded, whatever the watcher's subject.
- **Depth.** `current_run_depth` is set by the engine while a run
  executes; the emit-context provider copies it onto the event **at emit
  time**; the subscriber reads `event.context` only. A row past
  `FLOWS_EVENT_MAX_DEPTH` is not inserted; the drop is audited at most once
  per flow per hour.
- **Error flows** (Phase 20 D4, ADR-024 decision 4): when an unattended,
  non-error run ends `failed`, the same terminal write enqueues one `error`
  row for the flow's `error_flow` (`error:<run id>`), at the source's
  depth + 1 and **exempt from the depth cap** (an error run never fires an
  error flow, so it cannot chain). Its input is ids, the owner's flow name
  and closed codes only -- never step outputs, run input or messages.
- **Drain** (`drain`, from the tick): rows claimed oldest first with
  `select_for_update(skip_locked=True)`, each started or dropped with a
  closed code (`flow_disabled`, `not_approved`, `trigger_changed`,
  `not_error_flow`, `self_card`, `throttled`, `daily_cap`, `depth`,
  `internal`) in one transaction. A row whose processing raises is dropped
  `internal` (its savepoint rolled back) so the queue never stalls.
"""

import logging
import uuid
from contextvars import ContextVar
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from audit.models import AuditLog
from audit.services import record_audit
from core import events
from flows.event_kinds import RUN_FINISHED, emit_run_finished
from flows.models import Flow, FlowRun, FlowStepRun, FlowTriggerQueue, FlowVersion

logger = logging.getLogger(__name__)

EVENT = "event"
ERROR = "error"
# Phase 20 D4: an unattended run of these triggers that ends `failed` fires
# the flow's error flow. Never `manual` (the owner is watching) and never
# `error` (an error run's failure fires nothing: no recursion). `poll` runs
# exist since Phase 20 D5.
ERROR_SOURCE_TRIGGERS = frozenset({"schedule", "webhook", "event", "poll"})
ERROR_FLOW_NAME_MAX = 80
# The kinds a flow may watch. `flows.run_finished` is enqueued in-process by
# the terminal write; the others through the `core.events` subscriber.
APPROVALS_DECIDED = "approvals.decided"
SUBSCRIBED_KINDS = (
    "tasks.completed",
    APPROVALS_DECIDED,
    "harness.implementation_finished",
    "nodes.came_online",
)
TRIGGER_EVENT_KINDS = (*SUBSCRIBED_KINDS, RUN_FINISHED)
EVENT_TRIGGER_KEYS = frozenset({"kind", "event", "subject", "condition"})
# A flow with an `approval` step may watch `approvals.decided` only with an
# owner decision (its own card expiring would re-enter it with no person).
OWNER_DECISIONS = frozenset({"decision=approved", "decision=rejected"})
CONTEXT_KEY = "flows_depth"
PROCESSED_RETENTION = timedelta(days=7)
_DEPTH_DROP_TTL = 60 * 60
_QUEUE_DROP_TTL = 24 * 60 * 60
# Drain drops that can repeat for every row of a flapping source (the caps,
# and a target that is off or not an error flow while its sources keep
# failing) are audited at most once per flow, code and hour; the rest are
# logged.
_THROTTLED_DROP_CODES = frozenset({"throttled", "daily_cap", "not_error_flow", "flow_disabled"})
_FANOUT_DROP_TTL = 60 * 60

# The trigger depth of the flow run executing in this context (set by
# `engine._execute` for every run, manual included); None outside a run.
current_run_depth: ContextVar[int | None] = ContextVar("flows_current_run_depth", default=None)


# --- schema ---------------------------------------------------------------


def event_shape_problems(trigger: dict) -> list[tuple[str, str]]:
    """The workspace-independent checks of an event trigger (schema)."""
    problems = []
    if set(trigger) - EVENT_TRIGGER_KEYS:
        problems.append(("trigger", "unknown_keys"))
    kind = trigger.get("event")
    if not isinstance(kind, str) or kind not in TRIGGER_EVENT_KINDS or not events.get_kind(kind):
        problems.append(("trigger.event", "unknown_event"))
        kind = None
    subject = trigger.get("subject", "")
    if not isinstance(subject, str) or (subject and not events.SUBJECT_RE.match(subject)):
        problems.append(("trigger.subject", "subject_invalid"))
    condition = trigger.get("condition", "")
    if not isinstance(condition, str) or (
        kind is not None and not events.is_condition_allowed(kind, condition)
    ):
        problems.append(("trigger.condition", "bad_condition"))
    return problems


def event_trigger_problems(definition: dict, *, flow, actor) -> list[tuple[str, str]]:
    """The checks that need the flow and the owner (at `create_version` and
    again at `approve_version`): the subject exists in this workspace and the
    actor may see it (the owning app's callback, `for_actor()`), a flow never
    watches its own runs, and the loop shape."""
    trigger = definition.get("trigger") or {}
    if trigger.get("kind") != EVENT:
        return []
    kind = trigger.get("event")
    subject = trigger.get("subject", "") or ""
    condition = trigger.get("condition", "") or ""
    problems = []
    if kind == RUN_FINISHED and subject and subject == str(flow.pk):
        problems.append(("trigger.subject", "self_trigger"))
    elif subject and not events.validate_subject(kind, flow.workspace, actor, subject):
        problems.append(("trigger.subject", "subject_invalid"))
    if kind == APPROVALS_DECIDED and condition not in OWNER_DECISIONS:
        # Phase 21 D3: the loop shape follows the call graph -- the flow's
        # own steps or any callee's approved version (recursively) making a
        # card is the same loop.
        from flows.subflows import tree_uses_kind

        if tree_uses_kind(definition, "approval", workspace_id=flow.workspace_id):
            problems.append(("trigger.condition", "loop_shape"))
    return problems


# --- the one writer of the match columns -----------------------------------


def approved_trigger(flow):
    version = (
        FlowVersion.objects.filter(flow_id=flow.pk, status=FlowVersion.Status.APPROVED)
        .order_by("-number")
        .first()
    )
    if version is None or not isinstance(version.definition, dict):
        return None
    trigger = version.definition.get("trigger")
    return trigger if isinstance(trigger, dict) else None


def trigger_columns(flow, now=None) -> dict:
    """The match columns the flow should have now."""
    from flows.schedule import next_occurrence

    columns = {
        "trigger_kind": "",
        "trigger_event": "",
        "trigger_subject": "",
        "trigger_condition": "",
        "next_run_at": None,
    }
    if not flow.enabled or flow.deleted_at is not None:
        return columns
    trigger = approved_trigger(flow)
    if trigger is None:
        return columns
    kind = trigger.get("kind")
    if not isinstance(kind, str):
        return columns
    columns["trigger_kind"] = kind[:10]
    if kind == "schedule":
        columns["next_run_at"] = next_occurrence(trigger, now or timezone.now())
    elif kind == "poll":
        # Phase 20 D5: due at once -- the first poll (a baseline) runs on
        # the next tick, after approval, re-enable or restore + re-enable.
        columns["next_run_at"] = now or timezone.now()
    elif kind == EVENT:
        columns["trigger_event"] = str(trigger.get("event") or "")[:80]
        columns["trigger_subject"] = str(trigger.get("subject") or "")[:128]
        columns["trigger_condition"] = str(trigger.get("condition") or "")[:80]
    return columns


def sync_trigger(flow, now=None) -> dict:
    """Derive the match columns from the flow's current approved version and
    its `enabled` / `deleted_at` state, write them and mirror them on `flow`.
    No approved version, off or trashed: all cleared; schedule: the next
    occurrence; poll: now (Phase 20 D5); event: the columns set and no
    `next_run_at`."""
    fresh = Flow.all_objects.filter(pk=flow.pk).only("pk", "enabled", "deleted_at").first()
    if fresh is None:
        return {}
    columns = trigger_columns(fresh, now)
    Flow.all_objects.filter(pk=flow.pk).update(**columns)
    for name, value in columns.items():
        setattr(flow, name, value)
    return columns


# --- emit context ------------------------------------------------------------


def emit_context():
    """`core.events` emit-context provider: the executing run's depth, as a
    closed token, or nothing outside a run. No query."""
    depth = current_run_depth.get()
    if depth is None:
        return {}
    return {CONTEXT_KEY: str(int(depth))}


def _event_depth(event) -> int:
    """An emit made while a run executed is that run's depth + 1; any other
    emit (an owner action, a beat, a device) restarts at 0."""
    raw = event.context.get(CONTEXT_KEY) if event.context else None
    if raw is None:
        return 0
    try:
        return int(raw) + 1
    except ValueError:
        return 0


# --- enqueue ------------------------------------------------------------------


def _pending_subquery():
    return Coalesce(
        Subquery(
            FlowTriggerQueue.objects.filter(
                workspace_id=OuterRef("workspace_id"), status=FlowTriggerQueue.Status.PENDING
            )
            .values("workspace_id")
            .annotate(n=Count("id"))
            .values("n")[:1],
            output_field=IntegerField(),
        ),
        Value(0),
    )


def _matching(workspace_id, kind, subject, conditions):
    return (
        Flow.objects.filter(
            workspace_id=workspace_id,
            trigger_kind=EVENT,
            trigger_event=kind,
            enabled=True,
            trigger_condition__in=conditions,
        )
        .filter(Q(trigger_subject="") | Q(trigger_subject=subject))
        .order_by("created_at", "id")
    )


def _event_input(kind, subject, attrs, occurred_at, depth):
    return {
        "event": {
            "kind": kind,
            "subject": subject,
            "attrs": dict(attrs),
            "occurred_at": occurred_at.isoformat(),
            "depth": depth,
        }
    }


def _first(key, ttl) -> bool:
    """Throttle an audit row with a cache key; a cache failure fails open
    to a log line (the caller logs instead of auditing)."""
    try:
        return bool(cache.add(key, 1, timeout=ttl))
    except Exception:  # noqa: BLE001 -- any cache backend error
        return False


def _audit_dropped(*, workspace_id, flow_id, kind, reason, depth):
    record_audit(
        action="flow.trigger_dropped",
        actor=None,
        actor_type=AuditLog.ActorType.SYSTEM,
        workspace=_workspace(workspace_id),
        metadata={"flow": str(flow_id), "kind": kind, "reason": reason, "depth": depth},
    )


def _workspace(workspace_id):
    from workspaces.models import Workspace

    return Workspace.objects.filter(pk=workspace_id).first()


def _drop_over_depth(workspace_id, flow_ids, kind, depth):
    """Not inserted; audited at most once per flow per hour."""
    hour = timezone.now().strftime("%Y%m%d%H")
    for flow_id in flow_ids:
        if _first(f"flows:trigger:depth:{flow_id}:{hour}", _DEPTH_DROP_TTL):
            _audit_dropped(
                workspace_id=workspace_id, flow_id=flow_id, kind=kind, reason="depth", depth=depth
            )
        else:
            logger.warning("flows.trigger_dropped reason=depth flow=%s depth=%d", flow_id, depth)


def _drop_queue_full(workspace_id, flow_ids, kind, depth):
    """Skipped; audited once per workspace per day (the intents cap rule)."""
    day = timezone.now().strftime("%Y%m%d")
    if _first(f"flows:trigger:queue_full:{workspace_id}:{day}", _QUEUE_DROP_TTL):
        for flow_id in flow_ids:
            _audit_dropped(
                workspace_id=workspace_id,
                flow_id=flow_id,
                kind=kind,
                reason="queue_full",
                depth=depth,
            )
    else:
        logger.warning(
            "flows.trigger_dropped reason=queue_full workspace=%s dropped=%d",
            workspace_id,
            len(flow_ids),
        )


def _cap_fanout(workspace_id, kind, matched):
    """`matched` was fetched with one row past `FLOWS_EVENT_FANOUT_MAX`: when
    that row is there, the cap cut real matches. Keep the first N and audit
    the cut once per workspace, kind and hour (naming the first flow cut);
    log the rest. Never silent."""
    limit = settings.FLOWS_EVENT_FANOUT_MAX
    if len(matched) <= limit:
        return matched
    cut = matched[limit][0]
    hour = timezone.now().strftime("%Y%m%d%H")
    if _first(f"flows:trigger:fanout:{workspace_id}:{kind}:{hour}", _FANOUT_DROP_TTL):
        _audit_dropped(workspace_id=workspace_id, flow_id=cut, kind=kind, reason="fanout", depth=0)
    else:
        logger.warning(
            "flows.trigger_dropped reason=fanout workspace=%s kind=%s limit=%d",
            workspace_id,
            kind,
            limit,
        )
    return matched[:limit]


def _enqueue(*, workspace_id, matched, source_key, kind, input_, depth):
    """`matched` = [(flow_id, pending count)] from the one SELECT."""
    if not matched:
        return 0
    flow_ids = [flow_id for flow_id, _ in matched]
    if depth > settings.FLOWS_EVENT_MAX_DEPTH:
        _drop_over_depth(workspace_id, flow_ids, kind, depth)
        return 0
    room = settings.FLOWS_TRIGGER_QUEUE_MAX - matched[0][1]
    accepted, skipped = flow_ids[: max(room, 0)], flow_ids[max(room, 0) :]
    if skipped:
        _drop_queue_full(workspace_id, skipped, kind, depth)
    FlowTriggerQueue.objects.bulk_create(
        [
            FlowTriggerQueue(
                workspace_id=workspace_id,
                flow_id=flow_id,
                kind=FlowTriggerQueue.Kind.EVENT,
                source_key=source_key,
                input=input_,
                depth=depth,
            )
            for flow_id in accepted
        ],
        ignore_conflicts=True,
    )
    return len(accepted)


def on_event(event) -> int:
    """The `core.events` subscriber (dispatched after commit, isolated):
    one indexed SELECT and one bulk INSERT. The depth comes from the event's
    emit context, never from a query or the live ContextVar."""
    conditions = ["", *(f"{attr}={value}" for attr, value in event.attrs.items())]
    matched = list(
        _matching(event.workspace_id, event.kind, event.subject, conditions)
        .annotate(pending=_pending_subquery())
        .values_list("pk", "pending")[: settings.FLOWS_EVENT_FANOUT_MAX + 1]
    )
    depth = _event_depth(event)
    return _enqueue(
        workspace_id=event.workspace_id,
        matched=_cap_fanout(event.workspace_id, event.kind, matched),
        source_key=f"event:{event.id}"[:80],
        kind=event.kind,
        input_=_event_input(event.kind, event.subject, event.attrs, event.occurred_at, depth),
        depth=depth,
    )


def enqueue_for_terminal(run_id, status) -> int:
    """Inside the terminal write's transaction: enqueue every flow watching
    `flows.run_finished` of this run's flow (or any flow) with a matching
    condition -- never the source flow itself, whatever its subject -- and,
    for an unattended failure, the flow's error flow (D4). The source run is
    known, so the depth is exact."""
    row = (
        FlowRun.objects.filter(pk=run_id)
        .values("workspace_id", "flow_id", "trigger_depth", "trigger_kind", "flow__error_flow_id")
        .first()
    )
    if row is None:
        return 0
    if row["trigger_kind"] == FlowRun.TriggerKind.SUBFLOW:
        # Phase 21 D5: a subflow child enqueues no `flows.run_finished` rows
        # and no error row; its outcome reaches its parent, and only the
        # root fires its error flow (once). The event itself is emitted.
        return 0
    status = str(status)
    subject = str(row["flow_id"])
    matched = list(
        _matching(row["workspace_id"], RUN_FINISHED, subject, ["", f"status={status}"])
        .exclude(pk=row["flow_id"])
        .annotate(pending=_pending_subquery())
        .values_list("pk", "pending")[: settings.FLOWS_EVENT_FANOUT_MAX + 1]
    )
    depth = row["trigger_depth"] + 1
    enqueued = _enqueue(
        workspace_id=row["workspace_id"],
        matched=_cap_fanout(row["workspace_id"], RUN_FINISHED, matched),
        source_key=f"run:{run_id}",
        kind=RUN_FINISHED,
        input_=_event_input(RUN_FINISHED, subject, {"status": status}, timezone.now(), depth),
        depth=depth,
    )
    if (
        status == FlowRun.Status.FAILED
        and row["trigger_kind"] in ERROR_SOURCE_TRIGGERS
        and row["flow__error_flow_id"] is not None
        and row["flow__error_flow_id"] != row["flow_id"]
    ):
        enqueued += _enqueue_error(run_id, row, depth)
    return enqueued


def failed_input(run_id) -> dict:
    """The error flow's input (D4): ids, the owner's flow name (scrubbed,
    bounded), the trigger, the run's closed error code, the failing step's
    owner-authored id and the finish time -- never a step output, the run
    input or a message (ADR-019 decision 6: untrusted, derived)."""
    from flows.engine import _scrubbed

    run = (
        FlowRun.objects.filter(pk=run_id)
        .values("flow_id", "flow__name", "trigger_kind", "error_code", "finished_at")
        .first()
    )
    failed_step = (
        FlowStepRun.objects.filter(run_id=run_id, status=FlowStepRun.Status.FAILED)
        .order_by("-position")
        .values_list("step_id", "kind", "output")
        .first()
    )
    step_id, kind, output = failed_step or ("", "", None)
    # Phase 21 D5: the deepest failed child's closed code, carried up one
    # level per return onto the root's own failed `subflow` step row.
    subflow_code = (
        str(output.get("subflow_error_code") or "")[:32]
        if kind == "subflow" and isinstance(output, dict)
        else ""
    )
    finished_at = run["finished_at"] or timezone.now()
    return {
        "failed": {
            "flow_id": str(run["flow_id"]),
            "flow_name": _scrubbed(str(run["flow__name"] or ""))[:ERROR_FLOW_NAME_MAX],
            "run_id": str(run_id),
            "trigger": str(run["trigger_kind"]),
            "error_code": str(run["error_code"] or "")[:32],
            "step_id": str(step_id or "")[:32],
            "subflow_error_code": subflow_code,
            "finished_at": finished_at.isoformat(),
        }
    }


def _enqueue_error(run_id, row, depth) -> int:
    """One `error` row for the source flow's error flow. Exempt from the
    depth cap (an error run never fires an error flow); the workspace's
    queue cap still holds."""
    workspace_id = row["workspace_id"]
    target = row["flow__error_flow_id"]
    pending = FlowTriggerQueue.objects.filter(
        workspace_id=workspace_id, status=FlowTriggerQueue.Status.PENDING
    ).count()
    if pending >= settings.FLOWS_TRIGGER_QUEUE_MAX:
        _drop_queue_full(workspace_id, [target], ERROR, depth)
        return 0
    FlowTriggerQueue.objects.bulk_create(
        [
            FlowTriggerQueue(
                workspace_id=workspace_id,
                flow_id=target,
                kind=FlowTriggerQueue.Kind.ERROR,
                source_key=f"error:{run_id}",
                input=failed_input(run_id),
                depth=depth,
            )
        ],
        ignore_conflicts=True,
    )
    return 1


def run_terminal(run_id, status) -> None:
    """Every write that just made a run terminal calls this inside its own
    transaction: the `flows.run_finished` event (Phase 18 D5) and the
    in-process trigger rows (Phase 20 D3), together."""
    row = FlowRun.objects.filter(pk=run_id).values("workspace_id", "flow_id").first()
    if row is None:
        return
    emit_run_finished(workspace_id=row["workspace_id"], flow_id=row["flow_id"], status=status)
    enqueue_for_terminal(run_id, status)


# --- drain ------------------------------------------------------------------


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _trigger_still_matches(trigger, event) -> bool:
    if not isinstance(trigger, dict) or trigger.get("kind") != EVENT:
        return False
    if trigger.get("event") != event.get("kind"):
        return False
    subject = trigger.get("subject") or ""
    if subject and subject != event.get("subject"):
        return False
    condition = trigger.get("condition") or ""
    if condition:
        attr, _, value = condition.partition("=")
        if (event.get("attrs") or {}).get(attr) != value:
            return False
    return True


def _is_self_card(row, event) -> bool:
    """An expired card that a run of the same flow created (defence in depth
    behind `loop_shape`). An owner's approve/reject is not dropped. Phase 21
    D3: the card's run is followed up its `parent_run` chain, so a card a
    subflow child (or grandchild) made counts as its root's own."""
    if event.get("kind") != APPROVALS_DECIDED:
        return False
    if (event.get("attrs") or {}).get("decision") != "expired":
        return False
    request_id = _uuid(event.get("subject"))
    if request_id is None:
        return False
    run_ids = list(
        FlowStepRun.objects.filter(request_id=request_id).values_list("run_id", flat=True)[:5]
    )
    for run_id in run_ids:
        for _ in range(settings.FLOWS_EVENT_MAX_DEPTH + 1):
            found = FlowRun.objects.filter(pk=run_id).values("flow_id", "parent_run_id").first()
            if found is None:
                break
            if found["flow_id"] == row.flow_id:
                return True
            run_id = found["parent_run_id"]
            if run_id is None:
                break
    return False


def _cap_code(flow, now, trigger_kind=EVENT):
    """The per-flow hourly and daily caps, counted over runs of the row's
    own trigger kind (event rows count event runs, error rows error runs)."""
    recent = FlowRun.objects.filter(flow=flow, trigger_kind=trigger_kind)
    if (
        recent.filter(created_at__gte=now - timedelta(hours=1)).count()
        >= settings.FLOWS_EVENT_RUNS_PER_HOUR
    ):
        return "throttled"
    if (
        recent.filter(created_at__gte=now - timedelta(days=1)).count()
        >= settings.FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW
    ):
        return "daily_cap"
    return None


def _source_still_names(row) -> bool:
    """An `error:<run id>` row: whether the failed run's flow still points
    its `error_flow` at the row's flow (joined through the source run, one
    query). A source run already pruned cannot be checked: not started."""
    prefix = f"{ERROR}:"
    run_id = _uuid(row.source_key[len(prefix) :]) if row.source_key.startswith(prefix) else None
    if run_id is None:
        return False
    current = (
        FlowRun.objects.filter(pk=run_id, workspace_id=row.workspace_id)
        .values_list("flow__error_flow_id", flat=True)
        .first()
    )
    return current is not None and current == row.flow_id


def _check_row(row, now):
    """(flow, None) when the row may start, else (flow or None, drop code)."""
    flow = Flow.objects.select_related("workspace__owner").filter(pk=row.flow_id).first()
    if flow is None or not flow.enabled:
        return flow, "flow_disabled"
    trigger = approved_trigger(flow)
    if trigger is None:
        return flow, "not_approved"
    if row.kind == FlowTriggerQueue.Kind.ERROR:
        # D4: the target must be an error flow at fire time (the owner may
        # name one before approving its `error` version: a warning then).
        if trigger.get("kind") != ERROR:
            return flow, "not_error_flow"
        # ... and the source flow must still name it: an owner who changed
        # or cleared `error_flow` after the failure was enqueued wins.
        if not _source_still_names(row):
            return flow, "trigger_changed"
        return flow, _cap_code(flow, now, FlowRun.TriggerKind.ERROR)
    event = (row.input or {}).get("event") or {}
    if not _trigger_still_matches(trigger, event):
        return flow, "trigger_changed"
    if _is_self_card(row, event):
        return flow, "self_card"
    return flow, _cap_code(flow, now)


_START_CODES = {"flow_disabled", "not_approved", "trigger_changed", "depth"}


def _row_kind(row):
    if row.kind == FlowTriggerQueue.Kind.ERROR:
        return ERROR
    return ((row.input or {}).get("event") or {}).get("kind", row.kind)


def _drop(row, code):
    row.status = FlowTriggerQueue.Status.DROPPED
    row.drop_code = code
    row.save(update_fields=["status", "drop_code", "updated_at"])
    if code in _THROTTLED_DROP_CODES:
        # A flapping source can drop thousands of rows a day on the caps:
        # one audit row per flow, code and hour; the rest are logged.
        hour = timezone.now().strftime("%Y%m%d%H")
        if not _first(f"flows:trigger:{code}:{row.flow_id}:{hour}", _DEPTH_DROP_TTL):
            logger.warning(
                "flows.trigger_dropped reason=%s flow=%s depth=%d", code, row.flow_id, row.depth
            )
            return
    _audit_dropped(
        workspace_id=row.workspace_id,
        flow_id=row.flow_id,
        kind=_row_kind(row),
        reason=code,
        depth=row.depth,
    )


def _process(row, now):
    """Check and start one claimed row: `(run, None)` or `(None, drop
    code)`. An unexpected failure raises (the caller drops `internal`)."""
    from flows import services

    flow, code = _check_row(row, now)
    if code is not None:
        return None, code
    trigger_kind = (
        FlowRun.TriggerKind.ERROR
        if row.kind == FlowTriggerQueue.Kind.ERROR
        else FlowRun.TriggerKind.EVENT
    )
    try:
        run = services.start_unattended_run(
            flow, trigger_kind=trigger_kind, run_input=row.input, trigger_depth=row.depth
        )
    except services.FlowsThrottled:
        return None, "throttled"
    except services.FlowsError as exc:
        code = exc.code if exc.code in _START_CODES else "not_approved"
        if code == "trigger_changed" and trigger_kind == FlowRun.TriggerKind.ERROR:
            code = "not_error_flow"
        return None, code
    return run, None


def _drain_one(now) -> str | None:
    """Claim and process the oldest pending row; returns "started", a drop
    code, or None when nothing is pending. The row's work runs in a
    savepoint: an unexpected exception rolls it back (with any run or
    dispatch it made) and drops the row `internal`, so one bad row never
    stalls the queue. `UnattendedDenied` (a `BaseException`) is not caught:
    the drain must never run inside a context."""
    with transaction.atomic():
        row = (
            FlowTriggerQueue.objects.select_for_update(skip_locked=True)
            .filter(status=FlowTriggerQueue.Status.PENDING)
            .order_by("created_at", "id")
            .first()
        )
        if row is None:
            return None
        try:
            with transaction.atomic():
                run, code = _process(row, now)
        except Exception as exc:  # noqa: BLE001 -- any per-row failure
            logger.error(
                "flows.trigger_drain_failed row=%s flow=%s error=%s",
                row.pk,
                row.flow_id,
                type(exc).__name__,
            )
            run, code = None, "internal"
        if run is not None:
            row.status = FlowTriggerQueue.Status.STARTED
            row.run = run
            row.save(update_fields=["status", "run", "updated_at"])
            return "started"
        _drop(row, code)
        return code


def drain(now=None, limit=None) -> int:
    """From the tick, outside any unattended context: start (or drop) at
    most `FLOWS_TRIGGER_DRAIN_PER_TICK` pending rows, oldest first. Two
    overlapping ticks never take the same row (`skip_locked`). Returns how
    many runs started."""
    now = now or timezone.now()
    limit = settings.FLOWS_TRIGGER_DRAIN_PER_TICK if limit is None else limit
    started = 0
    for _ in range(max(limit, 0)):
        outcome = _drain_one(now)
        if outcome is None:
            break
        if outcome == "started":
            started += 1
    return started


def prune(now=None) -> int:
    """Processed rows older than 7 days (from the daily prune)."""
    now = now or timezone.now()
    deleted, _ = FlowTriggerQueue.objects.filter(
        status__in=[FlowTriggerQueue.Status.STARTED, FlowTriggerQueue.Status.DROPPED],
        updated_at__lt=now - PROCESSED_RETENTION,
    ).delete()
    return deleted


# --- registration -------------------------------------------------------------


def register():
    """`FlowsConfig.ready`: the emit-context provider and the subscriber."""
    events.register_emit_context(emit_context)
    for kind in SUBSCRIBED_KINDS:
        events.subscribe(kind, on_event)

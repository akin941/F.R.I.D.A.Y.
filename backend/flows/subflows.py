"""Subflows (Phase 21 D2-D5, ADR-025 decisions 1-3).

A caller's top-level `subflow` step runs another flow of the same workspace
as a **child run** of the callee's approved version; the caller waits on it
exactly as it waits on a card, and resumes at its next top-level step with
the child's bounded, scrubbed output (untrusted, derived data).

- **Save and approval** (`subflow_problems`, `call_graph`, `graph_problems`,
  `tree_uses_kind`, `review_tree`, `graph_lock`): the callee is a literal
  flow id reached through `for_actor()` in the caller's workspace; cycles
  and chains past `FLOWS_EVENT_MAX_DEPTH` are refused over the graph of
  approved versions, under a per-workspace advisory lock.
- **Run time** (`start_child`): inside the parent's own unattended context
  only the pinned `("subflow", <callee id>)` pair is allowed; the child row
  is created and the parent parked in one transaction. **Nothing here
  publishes a task from inside a run**: `dispatch_after` is called by the
  flows tasks after `engine.execute` has returned (its context closed), and
  `sweep` / `redispatch_if_child_done` are the tick's backstop, each
  re-publish claimed with a conditional UPDATE of `republished_at` (at
  most once per 5 minutes per run).
- **Return** (`resume_parent`): updates the parent's subflow step row in
  place and resumes the parent through `engine.execute`, which re-verifies
  the parent's own version first.

No approval is inherited: nothing here approves a version or creates,
approves or decides a card (a structural test pins it).
"""

import hashlib
import logging
from collections import defaultdict
from datetime import timedelta

from django.conf import settings
from django.db import connection, models, transaction
from django.utils import timezone

from audit.models import AuditLog
from audit.services import record_audit
from core.unattended import deny_if_unattended
from flows import approval
from flows.models import Flow, FlowRun, FlowStepRun, FlowVersion
from flows.schema import _uuid, subflow_callees, subflow_steps, subflow_trigger, uses_kind

logger = logging.getLogger(__name__)

SUBFLOW = "subflow"
# A queued child / a finished child's lost resume is re-published by the
# tick after this long, and then at most once per `REPUBLISH_EVERY`.
REPUBLISH_GRACE = timedelta(seconds=60)
REPUBLISH_EVERY = timedelta(minutes=5)
LIVE = (FlowRun.Status.QUEUED, FlowRun.Status.RUNNING, FlowRun.Status.WAITING)


class SubflowRefused(Exception):
    """`start_child` refused the call with closed `code` (the step's code)."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class ParentGone(Exception):
    """The parent was cancelled while its child was being created: nothing
    was written (the transaction rolled back)."""


def max_depth() -> int:
    return int(settings.FLOWS_EVENT_MAX_DEPTH)


# --- save and approval (D2, D3) -------------------------------------------------


def graph_lock(workspace_id) -> None:
    """Inside the caller's transaction, first: a transaction-scoped advisory
    lock per workspace, so two concurrent saves/approvals cannot each close
    half a cycle (no-op on other databases)."""
    if connection.vendor != "postgresql":
        return
    key = int(hashlib.sha256(f"flows-graph:{workspace_id}".encode()).hexdigest()[:15], 16)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])


def call_graph(workspace_id) -> dict[str, set[str]]:
    """`caller -> callees` over every approved version of the workspace's
    live flows (one query)."""
    rows = FlowVersion.objects.filter(
        status=FlowVersion.Status.APPROVED,
        flow__workspace_id=workspace_id,
        flow__deleted_at__isnull=True,
    ).values_list("flow_id", "definition")
    graph: dict[str, set[str]] = defaultdict(set)
    for flow_id, definition in rows:
        graph[str(flow_id)] |= set(subflow_callees(definition))
    return graph


def _reaches(graph, start, target) -> bool:
    seen, frontier = set(), [start]
    while frontier:
        node = frontier.pop()
        if node == target:
            return True
        if node in seen:
            continue
        seen.add(node)
        frontier.extend(graph.get(node, ()))
    return False


def _longest(graph, node, limit, _path=()) -> int:
    """The longest simple path (in links) from `node`, bounded by `limit + 1`."""
    if len(_path) > limit:
        return 0
    best = 0
    for nxt in graph.get(node, ()):
        if nxt == node or nxt in _path:
            continue
        best = max(best, 1 + _longest(graph, nxt, limit, (*_path, node)))
        if best > limit:
            break
    return best


def graph_problems(definition, *, flow) -> list[tuple[str, str]]:
    """The candidate definition replaces the flow's own edges in the graph
    of approved versions: a callee that reaches the flow is a cycle
    (`subflow_cycle`); a chain through the flow -- the longest path into it
    plus one link plus the longest path out of the callee -- past the depth
    cap is `subflow_too_deep`."""
    steps = subflow_steps(definition)
    if not steps:
        return []
    me = str(flow.pk)
    limit = max_depth()
    graph = call_graph(flow.workspace_id)
    graph[me] = set(subflow_callees(definition))
    reverse: dict[str, set[str]] = defaultdict(set)
    for caller, callees in graph.items():
        for callee in callees:
            reverse[callee].add(caller)
    into = _longest(reverse, me, limit)
    problems = []
    for index, step in steps:
        target = _uuid(step.get("flow"))
        if target is None:
            continue
        callee = str(target)
        path = f"steps[{index}].flow"
        if callee == me or _reaches(graph, callee, me):
            problems.append((path, "subflow_cycle"))
        elif into + 1 + _longest(graph, callee, limit) > limit:
            problems.append((path, "subflow_too_deep"))
    return problems


def subflow_problems(definition, *, flow, actor, review=False) -> list[tuple[str, str]]:
    """The workspace checks of a definition's `subflow` steps (at
    `create_version` and, with `review=True`, at the version review and
    approval): the callee is a live flow of this workspace the actor may
    see (`for_actor()`; else `subflow_invalid`), not the flow itself
    (`subflow_cycle`), and the graph checks. `review` adds the two checks
    that block approval but not a save (so the owner can build bottom-up):
    the callee is enabled with an approved `subflow` version
    (`subflow_not_callable`) and every input key is declared
    (`subflow_input_mismatch`)."""
    steps = subflow_steps(definition)
    if not steps:
        return []
    me = str(flow.pk)
    ids = [str(_uuid(step.get("flow"))) for _, step in steps if _uuid(step.get("flow"))]
    visible = {
        str(target.pk): target
        for target in Flow.objects.for_actor(actor, workspace=flow.workspace).filter(
            pk__in=[i for i in ids if i != me], workspace_id=flow.workspace_id
        )
    }
    problems = []
    graph_ok = True
    for index, step in steps:
        path = f"steps[{index}]"
        target = _uuid(step.get("flow"))
        if target is None:
            continue
        callee = str(target)
        if callee == me:
            problems.append((f"{path}.flow", "subflow_cycle"))
            graph_ok = False
            continue
        found = visible.get(callee)
        if found is None:
            problems.append((f"{path}.flow", "subflow_invalid"))
            graph_ok = False
            continue
        if not review:
            continue
        version = approval.approved_callee_version(callee, workspace_id=flow.workspace_id)
        if not found.enabled or version is None:
            problems.append((f"{path}.flow", "subflow_not_callable"))
            continue
        declared = set(subflow_trigger(version.definition).get("inputs") or [])
        if set(step.get("input") or {}) - declared:
            problems.append((f"{path}.input", "subflow_input_mismatch"))
    if graph_ok:
        problems += graph_problems(definition, flow=flow)
    return problems


def tree_uses_kind(definition, kind, *, workspace_id, _depth=0) -> bool:
    """Whether the definition's own steps or any callee's approved version,
    recursively over the call graph (at most the depth cap), use `kind`
    (Phase 21 D3: the `loop_shape` rule follows the call graph)."""
    if uses_kind(definition, kind):
        return True
    if _depth >= max_depth():
        return False
    for callee in subflow_callees(definition):
        version = approval.approved_callee_version(callee, workspace_id=workspace_id)
        if version is not None and tree_uses_kind(
            version.definition, kind, workspace_id=workspace_id, _depth=_depth + 1
        ):
            return True
    return False


def review_tree(definition, *, workspace_id, _depth=0) -> list[dict]:
    """The version review's folded picture (D4): per callee its name,
    approved version number, stored allowlist and its own callees, at most
    the depth cap deep. A callee that is not callable shows no version."""
    tree = []
    for callee in subflow_callees(definition):
        version = approval.approved_callee_version(callee, workspace_id=workspace_id)
        if version is None:
            tree.append(
                {"flow_id": callee, "name": "", "version": None, "allowlist": [], "nested": []}
            )
            continue
        nested = (
            review_tree(version.definition, workspace_id=workspace_id, _depth=_depth + 1)
            if _depth + 1 < max_depth()
            else []
        )
        tree.append(
            {
                "flow_id": callee,
                "name": version.flow.name,
                "version": version.number,
                "allowlist": version.effect_allowlist or [],
                "nested": nested,
            }
        )
    return tree


def disabled_callees(definition, *, workspace_id, _depth=0) -> list[str]:
    """Callee flow ids, at any depth of the approved call tree, that are
    turned off (not drift: their callers' steps fail `subflow_unavailable`)."""
    found = []
    if _depth >= max_depth():
        return found
    for callee in subflow_callees(definition):
        version = approval.approved_callee_version(callee, workspace_id=workspace_id)
        if version is None:
            continue
        if not version.flow.enabled:
            found.append(callee)
        found += disabled_callees(version.definition, workspace_id=workspace_id, _depth=_depth + 1)
    return found


def wait_started():
    """When a waiting run's wait began: its park time -- both parks (a card,
    a child) stamp `segment_started_at` in the parking UPDATE (a queryset
    `.update()` never bumps `updated_at`) -- falling back to `started_at` /
    `created_at` for rows parked before the closeout. Used for staleness
    and oldest-first order."""
    from django.db.models.functions import Coalesce

    return Coalesce("segment_started_at", "started_at", "created_at")


def lost_resumes(now, *, older_than=timedelta(minutes=5)) -> list[str]:
    """Waiting parents whose child has been terminal (or gone) longer than
    `older_than` -- a lost `resume_parent` the tick re-dispatches."""
    lost = []
    waiting = (
        FlowRun.objects.filter(status=FlowRun.Status.WAITING, state__has_key="subflow_step")
        .annotate(wait_started=wait_started())
        .order_by("wait_started")
        .values_list("pk", "state", "wait_started")
    )
    for parent_id, state, waited_from in waiting[:200]:
        child = (
            FlowRun.objects.filter(pk=(state or {}).get("child_run"))
            .values("status", "finished_at")
            .first()
        )
        if child is None:
            stale = waited_from < now - older_than
        else:
            stale = (
                child["status"] in FlowRun.TERMINAL
                and (child["finished_at"] or now) < now - older_than
            )
        if stale:
            lost.append(str(parent_id))
    return lost


def callers_of(flow) -> list[dict]:
    """Approved callers of `flow` in its workspace (`id`, `name`)."""
    rows = (
        FlowVersion.objects.filter(
            status=FlowVersion.Status.APPROVED,
            flow__workspace_id=flow.workspace_id,
            flow__deleted_at__isnull=True,
        )
        .exclude(flow_id=flow.pk)
        .order_by("flow__created_at")
        .values_list("flow_id", "flow__name", "definition")
    )
    me = str(flow.pk)
    return [
        {"id": str(flow_id), "name": name}
        for flow_id, name, definition in rows
        if me in subflow_callees(definition)
    ]


def subflow_warning(flow) -> str:
    """The flow page's warning about its approved version's own `subflow`
    steps: `subflow_drift` (a pin or a callee tree changed: unattended runs
    refuse `allowlist_drift`), `subflow_not_callable` (a callee has no
    approved `subflow` version) or `subflow_unavailable` (a callee is off);
    "" otherwise."""
    version = (
        FlowVersion.objects.filter(flow_id=flow.pk, status=FlowVersion.Status.APPROVED)
        .order_by("-number")
        .first()
    )
    if version is None:
        return ""
    entries = [
        e for e in (version.effect_allowlist or []) if e.get("effect") == approval.SUBFLOW_EFFECT
    ]
    if not entries:
        return ""
    for entry in entries:
        if (
            approval.approved_callee_version(entry["subject"], workspace_id=flow.workspace_id)
            is None
        ):
            return "subflow_not_callable"
    if approval.drift_chain(entries, workspace_id=flow.workspace_id) is not None:
        return "subflow_drift"
    enabled = set(
        Flow.objects.filter(
            pk__in=[e["subject"] for e in entries], workspace_id=flow.workspace_id, enabled=True
        ).values_list("pk", flat=True)
    )
    if len(enabled) < len(entries):
        return "subflow_unavailable"
    return ""


# --- run time (D3, D5) -------------------------------------------------------------


def ancestor_flow_ids(run) -> list[str]:
    """The run's own flow and its ancestors' flows, walking `parent_run`
    (at most the depth cap + 1 indexed lookups)."""
    found = [str(run.flow_id)]
    parent_id = run.parent_run_id
    for _ in range(max_depth() + 1):
        if parent_id is None:
            break
        row = FlowRun.objects.filter(pk=parent_id).values("flow_id", "parent_run_id").first()
        if row is None:
            break
        found.append(str(row["flow_id"]))
        parent_id = row["parent_run_id"]
    return found


def start_child(parent, step, child_input, *, budget, parent_state):
    """Create the child run of `step` and park the parent on it, in one
    transaction. Dispatches nothing. Raises `SubflowRefused(code)`,
    `ParentGone`, or `UnattendedDenied` (an unpinned callee inside an
    unattended parent)."""
    from workspaces.models import Workspace

    target = _uuid(step.get("flow"))
    if target is None:
        raise SubflowRefused("subflow_invalid")
    callee_id = str(target)
    # The one exception to "a run cannot start a run": allowed inside an
    # unattended parent only for the pair its approved definition pinned.
    deny_if_unattended(approval.SUBFLOW_EFFECT, subject=callee_id)
    # Run-time graph checks (defence in depth behind the static ones).
    if callee_id in ancestor_flow_ids(parent):
        raise SubflowRefused("subflow_cycle")
    depth = int(parent.trigger_depth or 0) + 1
    if depth > max_depth():
        raise SubflowRefused("subflow_too_deep")
    with transaction.atomic():
        Workspace.objects.select_for_update().filter(pk=parent.workspace_id).first()
        callee = (
            Flow.objects.select_for_update()
            .filter(pk=callee_id, workspace_id=parent.workspace_id, enabled=True)
            .first()
        )
        if callee is None:
            raise SubflowRefused("subflow_unavailable")
        version = approval.approved_callee_version(callee_id, workspace_id=parent.workspace_id)
        if version is None:
            raise SubflowRefused("subflow_unavailable")
        if parent.trigger_kind not in FlowRun.ATTENDED_TRIGGERS:
            stored = (
                FlowVersion.objects.filter(pk=parent.version_id)
                .values_list("effect_allowlist", flat=True)
                .first()
            ) or []
            pinned = next(
                (
                    entry.get("fingerprint")
                    for entry in stored
                    if entry.get("effect") == approval.SUBFLOW_EFFECT
                    and entry.get("subject") == callee_id
                ),
                None,
            )
            if pinned != approval.version_pin(version):
                raise SubflowRefused("subflow_drift")
        since = timezone.now() - timedelta(days=1)
        if (
            FlowRun.objects.filter(workspace_id=parent.workspace_id, created_at__gte=since).count()
            >= settings.FLOWS_RUNS_PER_DAY
        ):
            raise SubflowRefused("subflow_throttled")
        # The input contract: exactly the declared names (omitted -> null);
        # an undeclared key is dropped, never passed through.
        declared = subflow_trigger(version.definition).get("inputs") or []
        given = child_input if isinstance(child_input, dict) else {}
        child = FlowRun.objects.create(
            workspace_id=parent.workspace_id,
            flow=callee,
            version=version,
            trigger_kind=FlowRun.TriggerKind.SUBFLOW,
            requested_by=callee.workspace.owner,
            input={name: given.get(name) for name in declared},
            trigger_depth=depth,
            parent_run_id=parent.pk,
            subflow={"parent_step": step["id"], "budget_in": dict(budget)},
        )
        parked = FlowRun.objects.filter(pk=parent.pk, status=FlowRun.Status.RUNNING).update(
            status=FlowRun.Status.WAITING,
            waiting_request_id=None,
            # The park time (`wait_started`): the child-missing grace and
            # the lost-resume checks measure from here.
            segment_started_at=timezone.now(),
            messages=parent_state.get("messages") or [],
            step_count=parent_state.get("executed", 0),
            state={**parent_state, "subflow_step": step["id"], "child_run": str(child.pk)},
        )
        if not parked:
            # Cancelled meanwhile: roll the child back with the transaction.
            raise ParentGone()
        record_audit(
            action="flow.subflow_started",
            actor=None,
            actor_type=AuditLog.ActorType.SYSTEM,
            workspace=callee.workspace,
            resource=child,
            metadata={
                "parent_run": str(parent.pk),
                "child_run": str(child.pk),
                "flow": callee_id,
                "depth": depth,
            },
        )
        record_audit(
            action="flow.run_requested",
            actor=None,
            actor_type=AuditLog.ActorType.SYSTEM,
            workspace=callee.workspace,
            resource=child,
            metadata={
                "version": version.number,
                "trigger": FlowRun.TriggerKind.SUBFLOW,
                "depth": depth,
                "parent_run": str(parent.pk),
            },
        )
    return child


def child_result(run, context) -> tuple[object, bool]:
    """A succeeded child's `(result, truncated)`: the scrubbed output of its
    callee trigger's `output` step (None when "" or skipped), None +
    truncated past `FLOWS_SUBFLOW_OUTPUT_MAX_BYTES` (not a failure)."""
    from flows.engine import _scrubbed, _size

    trigger = subflow_trigger(run.version.definition) or {}
    output_id = trigger.get("output") or ""
    if not output_id or not context:
        return None, False
    value = _scrubbed((context.get("steps") or {}).get(output_id))
    if value is not None and _size(value) > settings.FLOWS_SUBFLOW_OUTPUT_MAX_BYTES:
        return None, True
    return value, False


def merge_subflow(patch: dict):
    """An UPDATE expression that merges `patch` into `FlowRun.subflow`
    (`jsonb ||`): `parent_step` and `budget_in` are never dropped."""
    from django.db.models import F, Func, JSONField, Value

    class _Concat(Func):
        arg_joiner = " || "
        template = "(%(expressions)s)"
        output_field = JSONField()

    return _Concat(F("subflow"), Value(patch, output_field=JSONField()))


# --- dispatch outside every context ------------------------------------------------


def _publish_execute(run_id) -> bool:
    from flows.tasks import execute_run

    try:
        execute_run.delay(str(run_id))
    except Exception as exc:  # noqa: BLE001 -- the tick's sweep publishes it again
        logger.warning("flows.subflow_publish_failed task=execute_run error=%s", type(exc).__name__)
        return False
    return True


def _publish_resume(child_id, parent_id=None) -> bool:
    from flows.tasks import resume_parent as task

    try:
        task.delay(str(child_id), str(parent_id) if parent_id else None)
    except Exception as exc:  # noqa: BLE001 -- the tick's sweep publishes it again
        logger.warning(
            "flows.subflow_publish_failed task=resume_parent error=%s", type(exc).__name__
        )
        return False
    return True


def dispatch_after(run) -> None:
    """Called by the flows tasks after `engine.execute` returned (no context
    is open: a publish from inside one is denied `celery_dispatch`): a run
    now waiting on a queued child publishes the child's `execute_run`; a
    child that is now terminal publishes its parent's `resume_parent`."""
    if run is None:
        return
    row = (
        FlowRun.objects.filter(pk=run.pk)
        .values("status", "state", "trigger_kind", "parent_run_id")
        .first()
    )
    if row is None:
        return
    state = row["state"] or {}
    if row["status"] == FlowRun.Status.WAITING and "subflow_step" in state:
        child_id = state.get("child_run")
        if FlowRun.objects.filter(pk=child_id, status=FlowRun.Status.QUEUED).exists():
            _publish_execute(child_id)
    if (
        row["trigger_kind"] == FlowRun.TriggerKind.SUBFLOW
        and row["status"] in FlowRun.TERMINAL
        and row["parent_run_id"] is not None
    ):
        _publish_resume(run.pk)


def publish_resume_for(run) -> None:
    """An owner web path (no context) that ended a child: resume its parent."""
    if run.parent_run_id is not None:
        _publish_resume(run.pk)


def _claim_republish(run_id, now) -> bool:
    """At most one re-publish per run per `REPUBLISH_EVERY`: the row count of
    a conditional UPDATE is the claim (two overlapping sweeps publish once)."""
    return bool(
        FlowRun.objects.filter(pk=run_id)
        .filter(
            models.Q(republished_at__isnull=True)
            | models.Q(republished_at__lte=now - REPUBLISH_EVERY)
        )
        .update(republished_at=now)
    )


def sweep(now=None) -> int:
    """From the tick (no context): publish `execute_run` for subflow children
    queued longer than a minute (a lost publish). Returns how many."""
    now = now or timezone.now()
    published = 0
    queued = FlowRun.objects.filter(
        trigger_kind=FlowRun.TriggerKind.SUBFLOW,
        status=FlowRun.Status.QUEUED,
        created_at__lt=now - REPUBLISH_GRACE,
    ).order_by("created_at")
    for run_id in queued.values_list("pk", flat=True)[:50]:
        if _claim_republish(run_id, now) and _publish_execute(run_id):
            published += 1
    return published


def redispatch_if_child_done(parent_id, now=None) -> bool:
    """A waiting parent whose child is terminal (or gone) for more than a
    minute -- a lost `resume_parent` -- is resumed by publishing it again
    (capped per run). A missing child is published with the parent's id so
    the parent ends `subflow_failed` instead of waiting forever."""
    now = now or timezone.now()
    parent = (
        FlowRun.objects.filter(
            pk=parent_id, status=FlowRun.Status.WAITING, state__has_key="subflow_step"
        )
        .annotate(wait_started=wait_started())
        .values("state", "wait_started")
        .first()
    )
    if parent is None:
        return False
    child_id = (parent["state"] or {}).get("child_run")
    child = FlowRun.objects.filter(pk=child_id).values("status", "finished_at").first()
    if child is None:
        if parent["wait_started"] > now - REPUBLISH_GRACE:
            return False
    elif child["status"] not in FlowRun.TERMINAL:
        return False
    elif (child["finished_at"] or now) > now - REPUBLISH_GRACE:
        return False
    if not _claim_republish(parent_id, now):
        return False
    return _publish_resume(child_id, parent_id)


# --- return (D5 "Return") ----------------------------------------------------------


def _carried_code(child) -> str:
    """The deepest failure's code: the child's own carried value when it
    failed `subflow_failed`, else its error code."""
    if child.error_code == "subflow_failed":
        output = (
            FlowStepRun.objects.filter(run=child, kind=SUBFLOW, status=FlowStepRun.Status.FAILED)
            .order_by("-position")
            .values_list("output", flat=True)
            .first()
        )
        if isinstance(output, dict) and output.get("subflow_error_code"):
            return str(output["subflow_error_code"])[:32]
    return str(child.error_code or "")[:32]


def _outcome(child, child_id, parent):
    """(outcome, step output, step status, step error code, tree budget)."""
    state = parent.state or {}
    fallback = {
        "executed": state.get("executed", 0),
        "stored_bytes": state.get("stored_bytes", 0),
        "retry_slept": state.get("retry_slept", 0.0),
    }
    if child is None:
        output = {
            "run_id": str(child_id),
            "status": "missing",
            "error_code": "",
            "subflow_error_code": "subflow_missing",
        }
        return "failed", output, FlowStepRun.Status.FAILED, "subflow_failed", fallback
    subflow = child.subflow or {}
    budget = subflow.get("budget_out") or subflow.get("budget_in") or fallback
    if child.status == FlowRun.Status.SUCCEEDED:
        output = {
            "run_id": str(child.pk),
            "status": "succeeded",
            "output": subflow.get("result"),
            "output_truncated": bool(subflow.get("result_truncated")),
        }
        return "succeeded", output, FlowStepRun.Status.SUCCEEDED, "", budget
    if child.status == FlowRun.Status.CANCELLED:
        output = {"run_id": str(child.pk), "status": "cancelled", "error_code": child.error_code}
        return "cancelled", output, FlowStepRun.Status.FAILED, "subflow_cancelled", budget
    output = {
        "run_id": str(child.pk),
        "status": "failed",
        "error_code": str(child.error_code or "")[:32],
        "subflow_error_code": _carried_code(child),
    }
    return "failed", output, FlowStepRun.Status.FAILED, "subflow_failed", budget


def resume_parent(child_id, parent_id=None):
    """Resume the parent waiting on `child_id` (the `resume_parent` task).
    The step row is updated first; the parent is then claimed (`waiting`,
    `state.child_run` = this child, `subflow_step` present -- a card resume
    can never claim it) and run by `engine.execute`, which re-verifies its
    own version. Returns the parent, or None when there is nothing to do
    (already resumed, cancelled, child not finished)."""
    from flows import engine

    child = (
        FlowRun.objects.select_related("version").filter(pk=child_id).first()
        if _uuid(str(child_id)) is not None
        else None
    )
    if child is not None:
        parent_id = child.parent_run_id
        if child.status not in FlowRun.TERMINAL:
            return None
    if parent_id is None:
        return None
    parent = (
        FlowRun.objects.select_related("version", "workspace", "requested_by")
        .filter(
            pk=parent_id,
            status=FlowRun.Status.WAITING,
            state__child_run=str(child_id),
            state__has_key="subflow_step",
        )
        .first()
    )
    if parent is None:
        return None
    step_id = parent.state["subflow_step"]
    outcome, output, step_status, step_error, budget = _outcome(child, child_id, parent)
    FlowStepRun.objects.filter(run=parent, step_id=step_id, path=step_id).update(
        output=output, status=step_status, error_code=step_error
    )
    return engine.execute(
        parent,
        resume={
            "child_run": str(child_id),
            "outcome": outcome,
            "output": output,
            "budget": budget,
        },
    )

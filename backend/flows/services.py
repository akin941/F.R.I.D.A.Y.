"""Owner-side services of `flows` (Phase 14 D5-D7): the only writers of
flows, versions and runs. Every writer starts with
`core.owner_web.require_owner_web` (the owner, a person, over the web, in a
workspace they own) and refuses inside an unattended context.
"""

import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models, transaction
from django.db.models import Exists, OuterRef
from django.db.models.functions import Cast
from django.utils import timezone

from audit.models import AuditLog
from audit.services import record_audit
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from flows import schema, triggers
from flows.engine import _scrubbed, proposable_gated_tools, readable_tools
from flows.models import Flow, FlowRun, FlowVersion
from workspaces.models import Workspace

MAX_INPUT_BYTES = 8 * 1024
# A scheduled start later than this past its due time is skipped, not run.
SCHEDULE_GRACE = timedelta(minutes=2)


class FlowsError(Exception):
    """Base of the service refusals; `code` is a closed token."""

    code = "invalid"

    def __init__(self, message="", *, code=None, problems=None):
        if code:
            self.code = code
        self.problems = problems or []
        super().__init__(message or self.code)


class FlowsPermissionDenied(FlowsError):
    code = "owner_required"


class FlowsThrottled(FlowsError):
    code = "throttled"


def _require_owner(*, actor, workspace, channel):
    deny_if_unattended("flow_write")
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise FlowsPermissionDenied(str(exc), code=exc.code) from None


def _audit(action, *, actor, workspace, resource=None, **metadata):
    record_audit(
        action=action, actor=actor, workspace=workspace, resource=resource, metadata=metadata
    )


def _clean_text(value, *, limit, field, required=False):
    if value is None:
        if required:
            raise FlowsError(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise FlowsError(f"{field} must be text.")
    value = value.strip()
    if required and not value:
        raise FlowsError(f"{field} is required.")
    if len(value) > limit:
        raise FlowsError(f"{field} is too long.")
    return value


def create_flow(*, actor, workspace, channel, name, description="", definition=None):
    _require_owner(actor=actor, workspace=workspace, channel=channel)
    name = _clean_text(name, limit=80, field="name", required=True)
    description = _clean_text(description, limit=500, field="description") or ""
    with transaction.atomic():
        flow = Flow.objects.create(
            workspace=workspace, name=name, description=description, created_by=actor
        )
        _audit("flow.created", actor=actor, workspace=workspace, resource=flow)
        if definition is not None:
            _create_version(flow, actor=actor, definition=definition)
    return flow


def draft_flow(*, actor, workspace, channel, request_text):
    """Branch 5 (ADR-019 decision 6): the assistant drafts a definition from
    the owner's words. Owner over the web only; nothing is saved -- the
    owner saves the draft (a new draft version) and approves it on review.
    Audited without the request or the draft."""
    from flows import drafting

    _require_owner(actor=actor, workspace=workspace, channel=channel)
    if not isinstance(request_text, str) or not request_text.strip():
        raise FlowsError("Describe the flow.", code="invalid")
    if len(request_text) > drafting.MAX_REQUEST_CHARS:
        raise FlowsError("The description is too long.", code="invalid")
    try:
        result = drafting.draft(actor=actor, workspace=workspace, request_text=request_text.strip())
    except drafting.DraftThrottled:
        raise FlowsThrottled("Daily draft limit reached.") from None
    except drafting.DraftError as exc:
        _audit("flow.draft_requested", actor=actor, workspace=workspace, outcome=exc.code)
        raise FlowsError("No usable draft.", code=exc.code) from None
    _audit(
        "flow.draft_requested",
        actor=actor,
        workspace=workspace,
        outcome="ok",
        problems=len(result["problems"]),
    )
    return result


def update_flow(flow, *, actor, channel, fields):
    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    unknown = set(fields) - {"name", "description", "enabled", "error_flow"}
    if unknown:
        raise FlowsError("Unknown fields.")
    changed = []
    if "error_flow" in fields:
        flow.error_flow = _error_flow_target(flow, actor=actor, value=fields["error_flow"])
        changed.append("error_flow")
    if "name" in fields:
        flow.name = _clean_text(fields["name"], limit=80, field="name", required=True)
        changed.append("name")
    if "description" in fields:
        flow.description = _clean_text(fields["description"], limit=500, field="description") or ""
        changed.append("description")
    toggled = False
    if "enabled" in fields:
        if not isinstance(fields["enabled"], bool):
            raise FlowsError("enabled must be true or false.")
        toggled = fields["enabled"] != flow.enabled
        flow.enabled = fields["enabled"]
        changed.append("enabled")
    if changed:
        with transaction.atomic():
            flow.save(update_fields=[*changed, "updated_at"])
            if toggled:
                # Phase 20 D3: the match columns follow `enabled`.
                # Re-enabling a schedule starts from the next future
                # occurrence: no stale run fires for the time it was off.
                triggers.sync_trigger(flow)
        _audit(
            "flow.updated",
            actor=actor,
            workspace=flow.workspace,
            resource=flow,
            fields=sorted(changed),
        )
    return flow


def _error_flow_target(flow, *, actor, value):
    """Phase 20 D4: the owner's error flow -- None, or a live flow of the
    same workspace that the actor may see (`for_actor()`), not the flow
    itself. Anything else (another workspace, trashed, unknown, malformed)
    is `error_flow_invalid`. Whether the target is approved with the
    `error` trigger is a warning (`error_flow_warning`), not a refusal: the
    drain drops `not_error_flow` until it is."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise FlowsError("error_flow must be a flow id.", code="error_flow_invalid")
    try:
        target_id = uuid.UUID(value)
    except ValueError:
        raise FlowsError("error_flow must be a flow id.", code="error_flow_invalid") from None
    if target_id == flow.pk:
        raise FlowsError("A flow cannot be its own error flow.", code="error_flow_invalid")
    target = (
        Flow.objects.for_actor(actor, workspace=flow.workspace)
        .filter(pk=target_id, workspace_id=flow.workspace_id)
        .first()
    )
    if target is None:
        raise FlowsError("No such flow in this workspace.", code="error_flow_invalid")
    return target


def error_flow_warning(flow) -> str:
    """ "" when the flow's error flow (if any) would run today; otherwise a
    closed code the flow page shows: `error_flow_disabled` (off or
    trashed) or `not_error_flow` (no approved `error`-trigger version).

    Phase 21 D8: the list views load the target (`select_related`) and its
    approved versions (`approved_versions_list`), so a list costs no query
    per row; without them (detail, preflight) two queries as before."""
    if flow.error_flow_id is None:
        return ""
    if Flow.error_flow.is_cached(flow):
        target = flow.error_flow
        if target is not None and target.deleted_at is not None:
            target = None
    else:
        target = Flow.objects.filter(pk=flow.error_flow_id).first()
    if target is None or not target.enabled:
        return "error_flow_disabled"
    approved = getattr(target, "approved_versions_list", None)
    if approved is not None:
        version = max(approved, key=lambda v: v.number, default=None)
        definition = version.definition if version is not None else None
        trigger = definition.get("trigger") if isinstance(definition, dict) else None
        trigger = trigger if isinstance(trigger, dict) else None
    else:
        trigger = triggers.approved_trigger(target)
    if not trigger or trigger.get("kind") != triggers.ERROR:
        return "not_error_flow"
    return ""


def _create_version(flow, *, actor, definition):
    from flows import subflows

    # Phase 21 D3: first, inside the caller's transaction -- the graph of
    # approved versions is read under the per-workspace advisory lock.
    subflows.graph_lock(flow.workspace_id)
    try:
        normalized = schema.validate_definition(
            definition,
            read_tools=readable_tools(flow.workspace),
            gated_tools=proposable_gated_tools(),
        )
    except schema.DefinitionError as exc:
        raise FlowsError("Invalid flow definition.", problems=exc.problems) from None
    event_problems = triggers.event_trigger_problems(normalized, flow=flow, actor=actor)
    # Phase 21 D2/D3: the callee checks a save can make (`subflow_invalid`,
    # `subflow_cycle`, `subflow_too_deep`); the callable/input checks block
    # approval only, so the owner can save a caller before its callee.
    event_problems += subflows.subflow_problems(normalized, flow=flow, actor=actor)
    if event_problems:
        raise FlowsError("Invalid flow definition.", problems=event_problems)
    locked = Flow.objects.select_for_update().filter(pk=flow.pk).first()
    if locked is None:
        raise FlowsError("This flow is in the trash.", code="conflict")
    last = locked.versions.order_by("-number").values_list("number", flat=True).first() or 0
    version = FlowVersion.objects.create(
        flow=locked,
        number=last + 1,
        definition=normalized,
        sha256=schema.definition_sha256(normalized),
        created_by=actor,
    )
    _audit(
        "flow.version_created",
        actor=actor,
        workspace=flow.workspace,
        resource=version,
        number=version.number,
        steps=len(normalized["steps"]),
    )
    return version


def create_version(flow, *, actor, channel, definition):
    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    with transaction.atomic():
        return _create_version(flow, actor=actor, definition=definition)


def preview_version(version, *, actor=None):
    """What the owner sees before approving (ADR-019 decisions 1-3). With
    the owner as `actor`, an event trigger is re-checked too (its subject
    still exists, not the flow itself, the loop shape -- Phase 20 D3), and
    so are the subflow steps (Phase 21 D2/D3: callable callees, declared
    inputs, the call graph). `subflows` folds the callee trees' effects for
    the owner's eyes (D4); the allowlist hash covers the callee pins."""
    from flows import approval, subflows

    workspace_id = version.flow.workspace_id
    allowlist = approval.effect_allowlist(version.definition, workspace_id=workspace_id)
    problems = approval.pinning_problems(version.definition) + approval.unavailable_tools(
        version.definition, readable_tools(version.flow.workspace)
    )
    if actor is not None:
        problems += triggers.event_trigger_problems(
            version.definition, flow=version.flow, actor=actor
        )
        problems += subflows.subflow_problems(
            version.definition, flow=version.flow, actor=actor, review=True
        )
    return {
        "sha256": version.sha256,
        "allowlist": allowlist,
        "allowlist_hash": approval.allowlist_hash(allowlist),
        "problems": [{"path": path, "code": code} for path, code in problems],
        "approvable": version.status == FlowVersion.Status.DRAFT and not problems,
        "subflows": subflows.review_tree(version.definition, workspace_id=workspace_id),
    }


def approve_version(version, *, actor, channel, sha256, allowlist_hash):
    """Approve one draft: the owner over the web, echoing the sha256 and
    the allowlist hash they were shown. Any other approved version of the
    flow is retired in the same transaction."""

    from flows import subflows

    flow = version.flow
    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    with transaction.atomic():
        # Phase 21 D3: the graph lock first, then the flow row (the order
        # `create_version` uses too), so two approvals cannot each close
        # half a cycle.
        subflows.graph_lock(flow.workspace_id)
        Flow.objects.select_for_update().filter(pk=flow.pk).first()
        version = FlowVersion.objects.get(pk=version.pk)
        if version.status != FlowVersion.Status.DRAFT:
            raise FlowsError("Only a draft can be approved.")
        if schema.definition_sha256(version.definition) != version.sha256:
            raise FlowsError("The version does not match its hash.", code="invalid")
        preview = preview_version(version, actor=actor)
        if preview["problems"]:
            raise FlowsError(
                "This version cannot be approved.",
                problems=[(p["path"], p["code"]) for p in preview["problems"]],
            )
        if sha256 != version.sha256 or allowlist_hash != preview["allowlist_hash"]:
            raise FlowsError("The version changed since you reviewed it.", code="conflict")
        now = timezone.now()
        FlowVersion.objects.filter(flow=flow, status=FlowVersion.Status.APPROVED).update(
            status=FlowVersion.Status.RETIRED
        )
        approved = FlowVersion.objects.filter(
            pk=version.pk, status=FlowVersion.Status.DRAFT
        ).update(
            status=FlowVersion.Status.APPROVED,
            approved_by=actor,
            approved_at=now,
            effect_allowlist=preview["allowlist"],
        )
        if not approved:
            raise FlowsError("Only a draft can be approved.")
        triggers.sync_trigger(flow, now)
        _audit(
            "flow.version_approved",
            actor=actor,
            workspace=flow.workspace,
            resource=version,
            number=version.number,
            effects=[f"{e['effect']}:{e['subject']}" for e in preview["allowlist"]],
        )
    version.refresh_from_db()
    return version


def retire_version(version, *, actor, channel):
    _require_owner(actor=actor, workspace=version.flow.workspace, channel=channel)
    with transaction.atomic():
        # The same lock as approval, so a retire cannot interleave with it.
        Flow.objects.select_for_update().filter(pk=version.flow_id).first()
        was = FlowVersion.objects.filter(pk=version.pk).values_list("status", flat=True).first()
        updated = FlowVersion.objects.filter(
            pk=version.pk,
            status__in=[FlowVersion.Status.DRAFT, FlowVersion.Status.APPROVED],
        ).update(status=FlowVersion.Status.RETIRED)
        if updated and was == FlowVersion.Status.APPROVED:
            # Phase 20 D3: a retired approved version's trigger stops
            # matching at once (its columns are cleared). Retiring a draft
            # leaves the approved version's cursor alone.
            triggers.sync_trigger(version.flow)
    if not updated:
        raise FlowsError("This version is already retired.")
    _audit(
        "flow.version_retired",
        actor=actor,
        workspace=version.flow.workspace,
        resource=version,
        number=version.number,
    )
    version.refresh_from_db()
    return version


def _resume_decided(workspace):
    """Waiting runs whose card is already decided (a lost dispatch) or,
    Phase 21 D5, whose child ended (or is gone) without resuming them.
    Oldest first, so a backlog never starves the oldest waits."""
    from flows import subflows
    from flows.engine import redispatch_if_decided

    waiting = (
        FlowRun.objects.filter(workspace=workspace, status=FlowRun.Status.WAITING)
        .annotate(wait_started=subflows.wait_started())
        .order_by("wait_started", "created_at")
        .values_list("pk", "state")[:50]
    )
    for run_id, state in waiting:
        if isinstance(state, dict) and "subflow_step" in state:
            subflows.redispatch_if_child_done(run_id)
        else:
            redispatch_if_decided(run_id)


def _stuck_filter(cutoff):
    """Runs left `running` by a dead worker, or `queued` with a lost
    dispatch, past twice the timeout. A running run is measured from its
    current segment (Phase 21: a resume after a long card or child wait is
    not reaped mid-segment); rows from before the column fall back to
    `started_at`."""
    return (
        models.Q(status=FlowRun.Status.RUNNING, segment_started_at__lt=cutoff)
        | models.Q(
            status=FlowRun.Status.RUNNING,
            segment_started_at__isnull=True,
            started_at__lt=cutoff,
        )
        | models.Q(status=FlowRun.Status.QUEUED, created_at__lt=cutoff)
    )


def _stuck_cutoff():
    return timezone.now() - timedelta(seconds=2 * settings.FLOWS_RUN_TIMEOUT_S + 60)


def _reap_stuck(workspace):
    cutoff = _stuck_cutoff()
    stuck = list(
        FlowRun.objects.filter(_stuck_filter(cutoff), workspace=workspace).values_list(
            "pk", "status"
        )
    )
    for run_id, run_status in stuck:
        with transaction.atomic():
            reaped = FlowRun.objects.filter(pk=run_id, status=run_status).update(
                status=FlowRun.Status.FAILED, error_code="timeout", finished_at=timezone.now()
            )
            if reaped:
                triggers.run_terminal(run_id, FlowRun.Status.FAILED)
        if reaped:
            record_finished(FlowRun.objects.get(pk=run_id))
    _resume_decided(workspace)


def reap_stuck_runs():
    """Every tick: reap stuck runs and resume runs whose card was decided
    (a lost dispatch), in every workspace that has one -- not only when a
    new run starts."""
    from workspaces.models import Workspace

    workspace_ids = set(
        FlowRun.objects.filter(_stuck_filter(_stuck_cutoff())).values_list(
            "workspace_id", flat=True
        )
    ) | set(
        FlowRun.objects.filter(status=FlowRun.Status.WAITING).values_list("workspace_id", flat=True)
    )
    for workspace in Workspace.objects.filter(pk__in=workspace_ids):
        _reap_stuck(workspace)


def _lock_live_enabled(flow):
    """Inside the run-creating transaction: the flow row, locked, still live
    and on. `trash_flow` takes the same row lock, so a run is either created
    before the trash (and then cancelled by it) or refused after it."""
    if Flow.objects.select_for_update().filter(pk=flow.pk, enabled=True).first() is None:
        raise FlowsError("This flow is disabled.")


def request_run(flow, *, actor, channel, run_input=None):
    """Queue a manual (attended) run of the flow's latest version."""
    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    if not flow.enabled:
        raise FlowsError("This flow is disabled.")
    run_input = {} if run_input is None else run_input
    if not isinstance(run_input, dict):
        raise FlowsError("input must be an object.")
    if len(json.dumps(run_input, ensure_ascii=False).encode()) > MAX_INPUT_BYTES:
        raise FlowsError("input is too large.")
    version = flow.versions.order_by("-number").first()
    if version is None or version.status == FlowVersion.Status.RETIRED:
        raise FlowsError("This flow has no runnable version.")
    _reap_stuck(flow.workspace)
    # The run input is owner-typed, but it is stored and shown back: scrub it.
    run_input = _scrubbed(run_input)
    with transaction.atomic():
        # One lock per workspace, so concurrent requests cannot both pass
        # the daily cap.
        Workspace.objects.select_for_update().filter(pk=flow.workspace_id).first()
        _lock_live_enabled(flow)
        since = timezone.now() - timedelta(days=1)
        if (
            FlowRun.objects.filter(workspace=flow.workspace, created_at__gte=since).count()
            >= settings.FLOWS_RUNS_PER_DAY
        ):
            raise FlowsThrottled("The daily run limit is reached.")
        run = FlowRun.objects.create(
            workspace=flow.workspace,
            flow=flow,
            version=version,
            trigger_kind=FlowRun.TriggerKind.MANUAL,
            requested_by=actor,
            input=run_input,
        )
        _audit(
            "flow.run_requested",
            actor=actor,
            workspace=flow.workspace,
            resource=run,
            version=version.number,
        )
        transaction.on_commit(lambda: _dispatch(run.pk))
    return run


def start_unattended_run(flow, *, trigger_kind, run_input=None, trigger_depth=0):
    """Queue an unattended run of the flow's approved version (ADR-019).
    Called by triggers (branch 3), never by a view: there is no owner in
    the loop, so the version must be approved; the run task re-verifies it
    and opens the allowlisted context itself. A flow run cannot start
    another run ("cron cannot create cron"): an event-triggered run is
    started by the tick's queue drain, outside any unattended context, with
    the row's `trigger_depth` (Phase 20 D3)."""
    deny_if_unattended("flow_run_start")
    if trigger_kind in FlowRun.ATTENDED_TRIGGERS:
        raise FlowsError("An attended trigger needs the owner.")
    if trigger_kind == FlowRun.TriggerKind.SUBFLOW:
        # Phase 21 D2: only `flows.subflows.start_child` creates such runs.
        raise FlowsError("A subflow runs only from its caller.", code="trigger_changed")
    if trigger_kind not in FlowRun.TriggerKind.values:
        raise FlowsError("Unknown trigger.")
    if not flow.enabled:
        raise FlowsError("This flow is disabled.", code="flow_disabled")
    version = flow.versions.filter(status=FlowVersion.Status.APPROVED).order_by("-number").first()
    if version is None:
        raise FlowsError("This flow has no approved version.", code="not_approved")
    if version.definition.get("trigger", {}).get("kind") != trigger_kind:
        raise FlowsError("The approved version has another trigger.", code="trigger_changed")
    # Phase 20 D4: an error run may sit one link past the cap (error rows
    # are exempt from it; an error run never fires an error flow).
    max_depth = settings.FLOWS_EVENT_MAX_DEPTH + (
        1 if trigger_kind == FlowRun.TriggerKind.ERROR else 0
    )
    if (
        not isinstance(trigger_depth, int)
        or isinstance(trigger_depth, bool)
        or not 0 <= trigger_depth <= max_depth
    ):
        raise FlowsError("The trigger chain is too deep.", code="depth")
    run_input = _scrubbed(run_input if isinstance(run_input, dict) else {})
    owner = flow.workspace.owner
    _reap_stuck(flow.workspace)
    with transaction.atomic():
        Workspace.objects.select_for_update().filter(pk=flow.workspace_id).first()
        _lock_live_enabled(flow)
        since = timezone.now() - timedelta(days=1)
        if (
            FlowRun.objects.filter(workspace=flow.workspace, created_at__gte=since).count()
            >= settings.FLOWS_RUNS_PER_DAY
        ):
            raise FlowsThrottled("The daily run limit is reached.")
        run = FlowRun.objects.create(
            workspace=flow.workspace,
            flow=flow,
            version=version,
            trigger_kind=trigger_kind,
            requested_by=owner,
            input=run_input,
            trigger_depth=trigger_depth,
        )
        record_audit(
            action="flow.run_requested",
            actor=None,
            actor_type=AuditLog.ActorType.SYSTEM,
            workspace=flow.workspace,
            resource=run,
            metadata={"version": version.number, "trigger": trigger_kind, "depth": trigger_depth},
        )
        transaction.on_commit(lambda: _dispatch(run.pk))
    return run


def _dispatch(run_id):
    from flows.tasks import execute_run

    try:
        execute_run.delay(str(run_id))
    except Exception:  # noqa: BLE001 -- a lost publish fails the run, audited
        with transaction.atomic():
            failed = FlowRun.objects.filter(pk=run_id, status=FlowRun.Status.QUEUED).update(
                status=FlowRun.Status.FAILED, error_code="internal", finished_at=timezone.now()
            )
            if failed:
                triggers.run_terminal(run_id, FlowRun.Status.FAILED)
        if failed:
            record_finished(FlowRun.objects.get(pk=run_id))


def cancel_run(run, *, actor, channel, _cascade=False):
    """Cancel a live run (owner, web). Phase 21 D5: the run first, then its
    live child, recursively (which withdraws the child's card); cancelling
    a child directly resumes its parent, which ends `subflow_cancelled`."""
    _require_owner(actor=actor, workspace=run.workspace, channel=channel)
    waiting_on = run.waiting_request_id
    with transaction.atomic():
        updated = FlowRun.objects.filter(
            pk=run.pk,
            status__in=[FlowRun.Status.QUEUED, FlowRun.Status.RUNNING, FlowRun.Status.WAITING],
        ).update(status=FlowRun.Status.CANCELLED, waiting_request_id=None)
        if updated:
            triggers.run_terminal(run.pk, FlowRun.Status.CANCELLED)
    if not updated:
        raise FlowsError("This run has already finished.")
    if waiting_on is not None:
        # A cancelled run's pending card is withdrawn, not left to decide.
        from approvals.models import ApprovalRequest
        from approvals.services import revoke_request

        card = ApprovalRequest.objects.filter(pk=waiting_on).first()
        if card is not None:
            revoke_request(approval_request=card, actor=actor)
        FlowRun.objects.filter(pk=run.pk).update(finished_at=timezone.now(), state={})
    FlowRun.objects.filter(pk=run.pk, started_at__isnull=True).update(finished_at=timezone.now())
    _audit("flow.run_cancelled", actor=actor, workspace=run.workspace, resource=run)
    for child in FlowRun.objects.filter(
        parent_run=run,
        workspace_id=run.workspace_id,
        status__in=[FlowRun.Status.QUEUED, FlowRun.Status.RUNNING, FlowRun.Status.WAITING],
    ):
        try:
            cancel_run(child, actor=actor, channel=channel, _cascade=True)
        except FlowsError:
            pass  # it finished meanwhile
    run.refresh_from_db()
    if not _cascade and run.parent_run_id is not None:
        from flows import subflows

        # An owner path, outside any context: publishing is allowed here.
        subflows.publish_resume_for(run)
    return run


def finished_by_this_call(run) -> bool:
    """True when the `engine.execute` call that returned `run` wrote its
    terminal `finished_at` (the conditional UPDATE's row count): the one
    caller that records `flow.run_finished`. A duplicate delivery, or a
    duplicate resume that lost the claim, returns the run unchanged with
    `finished_now` False -- recording again would double the audit row."""
    return bool(getattr(run, "finished_now", False)) and run.status in FlowRun.TERMINAL


RUN_FINISHED_ACTION = "flow.run_finished"
# The backfill (`backfill_finished_audits`) looks at runs that finished
# between `FINISHED_AUDIT_WINDOW` and `FINISHED_AUDIT_GRACE` ago, at most
# `FINISHED_AUDIT_BATCH` per tick.
FINISHED_AUDIT_GRACE = timedelta(minutes=5)
FINISHED_AUDIT_WINDOW = timedelta(days=1)
FINISHED_AUDIT_BATCH = 200


def record_finished(run, *, backfilled=False):
    record_audit(
        action=RUN_FINISHED_ACTION,
        actor=run.requested_by,
        workspace=run.workspace,
        resource=run,
        metadata={
            **({"backfilled": True} if backfilled else {}),
            "status": run.status,
            "error_code": run.error_code,
            "executed_steps": run.step_count,
            "recorded_steps": run.steps.count(),
            # Phase 20 D2: retry attempts (step rows past a first try).
            "retries": run.steps.filter(attempt__gt=1).count(),
            # Phase 21 D6: a subflow child names its caller run.
            **({"parent_run": str(run.parent_run_id)} if run.parent_run_id else {}),
        },
    )


def backfill_finished_audits(now=None) -> int:
    """Every tick (Phase 21 closeout): a worker that died between a run's
    terminal UPDATE and `record_finished` left no `flow.run_finished` row,
    and a redelivery of its task no-ops (the claim fails). Record the
    missing row, marked `backfilled`, for `succeeded` / `failed` runs that
    finished inside the window but before the grace (so a live worker's own
    write is never raced). Bounded per tick; idempotent: each run is locked
    and re-checked before its row is written, so overlapping ticks write it
    once. `cancelled` runs are left alone: an owner cancel of a queued or
    waiting run never records `flow.run_finished` (`flow.run_cancelled`
    is its row). Returns how many rows were written."""
    now = now or timezone.now()
    label = FlowRun._meta.label_lower
    since = now - FINISHED_AUDIT_WINDOW
    # Rows already recorded are excluded in SQL, so a full batch of recorded
    # runs never hides an older unrecorded one. The audit row is written
    # after the terminal UPDATE: bounding its `created_at` by the window
    # keeps the subquery on the (action, created_at) index.
    recorded = AuditLog.objects.filter(
        action=RUN_FINISHED_ACTION,
        resource_type=label,
        created_at__gte=since,
        resource_id=Cast(OuterRef("pk"), models.CharField()),
    )
    candidates = [
        str(pk)
        for pk in FlowRun.objects.filter(
            status__in=[FlowRun.Status.SUCCEEDED, FlowRun.Status.FAILED],
            finished_at__gte=since,
            finished_at__lt=now - FINISHED_AUDIT_GRACE,
        )
        .exclude(Exists(recorded))
        .order_by("-finished_at")
        .values_list("pk", flat=True)[:FINISHED_AUDIT_BATCH]
    ]
    written = 0
    for run_id in candidates:
        with transaction.atomic():
            run = (
                FlowRun.objects.select_for_update(of=("self",))
                .select_related("workspace", "requested_by")
                .filter(pk=run_id)
                .first()
            )
            if (
                run is None
                or AuditLog.objects.filter(
                    action=RUN_FINISHED_ACTION, resource_type=label, resource_id=run_id
                ).exists()
            ):
                continue
            record_finished(run, backfilled=True)
            written += 1
    return written


def set_webhook_secret(flow, *, actor, channel):
    """Rotate the flow's webhook secret; returns the clear secret, shown to
    the owner once and never stored in clear (ADR-019 decision 10)."""
    from flows.schedule import CredentialKeyMissing, new_secret

    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    try:
        secret, encrypted = new_secret()
    except CredentialKeyMissing:
        raise FlowsError(
            "FRIDAY_CREDENTIAL_KEY is not set on the server.", code="invalid"
        ) from None
    flow.webhook_secret = encrypted
    flow.webhook_secret_set_at = timezone.now()
    flow.save(update_fields=["webhook_secret", "webhook_secret_set_at", "updated_at"])
    _audit("flow.webhook_secret_rotated", actor=actor, workspace=flow.workspace, resource=flow)
    return secret


def clear_webhook_secret(flow, *, actor, channel):
    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    flow.webhook_secret = ""
    flow.webhook_secret_set_at = None
    flow.save(update_fields=["webhook_secret", "webhook_secret_set_at", "updated_at"])
    _audit("flow.webhook_secret_cleared", actor=actor, workspace=flow.workspace, resource=flow)


def reset_poll(flow, *, actor, channel):
    """Phase 20 D5: forget what the flow's poll trigger has seen (owner,
    web; refused inside any unattended context): the next poll -- due at
    once -- baselines again and starts no run. Audited `flow.poll_reset`
    without content."""
    from flows import polling

    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    with transaction.atomic():
        had_state = polling.reset(flow)
        # A poll flow is due again at once (`sync_trigger`: poll -> now).
        triggers.sync_trigger(flow)
    _audit(
        "flow.poll_reset", actor=actor, workspace=flow.workspace, resource=flow, had_state=had_state
    )
    return flow


def run_due_schedules(now=None):
    """The beat's one step: start every enabled flow whose approved
    schedule is due. Each row is claimed by advancing `next_run_at` to the
    next future occurrence first (a crash skips one run, never repeats
    it; missed runs are not caught up). Runs outside any unattended
    context (ADR-019 decision 5)."""
    from flows.schedule import next_occurrence

    now = now or timezone.now()
    started = 0
    # Phase 20 D3: only schedule rows (`trigger_kind`, set by `sync_trigger`).
    due = Flow.objects.filter(
        trigger_kind="schedule", enabled=True, next_run_at__lte=now
    ).values_list("pk", "next_run_at")[:200]
    for flow_id, due_at in due:
        flow = Flow.objects.select_related("workspace__owner").get(pk=flow_id)
        version = (
            flow.versions.filter(status=FlowVersion.Status.APPROVED).order_by("-number").first()
        )
        trigger = version.definition.get("trigger", {}) if version else {}
        following = next_occurrence(trigger, now) if trigger.get("kind") == "schedule" else None
        claimed = Flow.objects.filter(
            pk=flow_id, trigger_kind="schedule", next_run_at=due_at
        ).update(next_run_at=following)
        if not claimed or following is None:
            continue
        if now - due_at > SCHEDULE_GRACE:
            # Missed (the beat was down): advance only, never catch up.
            continue
        try:
            start_unattended_run(flow, trigger_kind=FlowRun.TriggerKind.SCHEDULE)
            started += 1
        except FlowsError:
            continue
    return started


def prune_runs(now=None):
    """Finished runs older than FLOWS_RUN_RETENTION_DAYS (step runs go with
    them by cascade)."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.FLOWS_RUN_RETENTION_DAYS)
    _, per_model = FlowRun.objects.filter(
        status__in=list(FlowRun.TERMINAL), finished_at__lt=cutoff
    ).delete()
    return per_model.get("flows.FlowRun", 0)


# --- trash (ADR-009) ---


def trash_flow(flow, *, actor, channel):
    """Move the flow to the trash (ADR-009): reversible. It stops at once --
    turned off, no next run, every live run cancelled (a waiting run's card
    is withdrawn) -- and disappears from every list, trigger and webhook.
    Purged for good TRASH_RETENTION_DAYS later by the daily prune."""
    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    with transaction.atomic():
        locked = Flow.objects.select_for_update().filter(pk=flow.pk).first()
        if locked is None:
            raise FlowsError("This flow is already in the trash.", code="conflict")
        locked.deleted_at = timezone.now()
        locked.enabled = False
        locked.save(update_fields=["deleted_at", "enabled", "updated_at"])
        triggers.sync_trigger(locked)
    live = FlowRun.objects.filter(
        flow=locked,
        status__in=[FlowRun.Status.QUEUED, FlowRun.Status.RUNNING, FlowRun.Status.WAITING],
    )
    for run in live:
        try:
            cancel_run(run, actor=actor, channel=channel)
        except FlowsError:
            pass  # it finished meanwhile
    _audit("flow.trashed", actor=actor, workspace=locked.workspace, resource=locked)
    return locked


def restore_flow(flow_id, *, actor, channel):
    """Bring a trashed flow back, turned off: the owner turns it on (which
    starts from the next future occurrence) when they want it to run."""
    flow = Flow.all_objects.for_actor(actor).filter(pk=flow_id, deleted_at__isnull=False).first()
    if flow is None:
        return None
    _require_owner(actor=actor, workspace=flow.workspace, channel=channel)
    with transaction.atomic():
        # Back turned off, whatever a stale write set meanwhile.
        updated = Flow.all_objects.filter(pk=flow.pk, deleted_at__isnull=False).update(
            deleted_at=None, enabled=False, updated_at=timezone.now()
        )
        if updated:
            # Off, so its trigger columns stay cleared until re-enabled.
            triggers.sync_trigger(flow)
    if not updated:
        raise FlowsError("This flow is not in the trash.", code="conflict")
    flow.refresh_from_db()
    _audit("flow.restored", actor=actor, workspace=flow.workspace, resource=flow)
    return flow


def purge_expired_trashed_flows(now=None):
    """Retention sweep (ADR-009): flows trashed more than
    TRASH_RETENTION_DAYS ago are deleted with their versions and runs.
    Runs first (they PROTECT their version). Audited per flow, no content."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.TRASH_RETENTION_DAYS)
    purged = 0
    for flow_id in list(
        Flow.all_objects.filter(deleted_at__lt=cutoff).values_list("pk", flat=True)
    ):
        with transaction.atomic():
            flow = (
                Flow.all_objects.select_for_update()
                .select_related("workspace")
                .filter(pk=flow_id, deleted_at__lt=cutoff)
                .first()
            )
            if flow is None:
                continue
            FlowRun.objects.filter(flow=flow).delete()
            workspace = flow.workspace
            flow.delete()
            _audit("flow.purged", actor=None, workspace=workspace, flow=str(flow_id))
            purged += 1
    return purged

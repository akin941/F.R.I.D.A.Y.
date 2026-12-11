"""Poll triggers (Phase 20 D5, ADR-024 decision 5).

A flow's approved version may name `{"kind": "poll", "tool": "<read>",
"args": {...literal...}, "every_minutes": 5..1440}`. Which reads may be
polled, and which field identifies an item, is declared by reviewed
connector code (`tools.registry.PollItems`, reached through the registry
only -- `flows` never imports `connectors`), never by the owner.

- **Claim.** `run_due_polls` (from the tick) takes only `trigger_kind="poll"`
  rows (the schedule claim takes only schedule rows), advances their
  `next_run_at` to `now + every_minutes` first (doubling after
  `FLOWS_POLL_FAILURE_BACKOFF` consecutive failures, up to 24 h; never
  catching up) and dispatches `flows.tasks.poll_flow(flow_id)` (ids only).
  Phase 21 D7: after a `poll_rate_limited` outcome the claim only moves
  `next_run_at` to `last_polled_at + FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES`
  while that is ahead (a deferred outcome, never a failure).
- **Created time (Phase 21 D7).** For a read whose `PollItems` names a
  `created_field`, an unseen item created before the baseline (minus
  `FLOWS_POLL_CREATED_SKEW_S`) or without a usable creation time is marked
  seen without firing (a windowed list that slides never fires old items).
- **Poll.** `poll(flow_id)` re-reads the approved version and re-verifies
  it (`engine.verified_allowlist`, shared with every run), then reads once
  inside its own unattended context `flowpoll:<flow id>` whose allowed
  effects are exactly that tool's `read_tool` and `connector_read` pairs
  and whose purposes are empty (no model call, no card, no write: every
  other effect is denied and recorded, source `flows.poll`).
- **Lock.** One poll per flow at a time: a transaction-scoped advisory
  try-lock keyed by the flow, then the state row with
  `select_for_update(nowait=True)`. A concurrent poll (a redelivery, a slow
  poll overlapping the next claim) reads nothing and ends `poll_busy`. The
  advisory lock (not the flow row) keeps the tick's claim from waiting
  behind a read.
- **Delta.** The first poll, or a changed `{tool, args}`, is a baseline: it
  records every current item's digest and starts nothing (old items are
  never "new"). Later polls start at most one run carrying only the new
  items (scrubbed, at most `FLOWS_POLL_MAX_ITEMS`, at most
  `FLOWS_POLL_INPUT_MAX_BYTES`; the rest wait for the next poll) as
  `input.items` -- derived data, never a scope or destination. The run
  start and the seen update commit together: a refused start marks nothing
  seen. A failed first poll leaves no state row (its closed code is still
  shown on the flow page: `last_stateless_failure`, from its `flow.poll`
  audit row). Every poll moves the digests of the items still in the
  result to the newest end of `seen` (`_refreshed`), so the cap never
  evicts an item the read still returns.
- **Untrusted.** Items are connector data: they choose nothing (the tool,
  its arguments and every effect are the approved version's), they reach
  an `llm` step only fenced and a notice never. The state stores digests
  (`sha256(source_sha256 + key)[:32]`) and closed outcome codes only.
"""

import hashlib
import json
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from rest_framework import serializers

from audit.models import AuditLog
from audit.services import record_audit
from audit.unattended import DenialRecorder
from core.channels import CHANNEL_FLOW
from core.context import request_id_var
from core.unattended import UnattendedDenied, unattended_run
from flows.models import Flow, FlowPollState, FlowRun, FlowVersion
from tools import registry

logger = logging.getLogger(__name__)

POLL = "poll"
POLL_TRIGGER_KEYS = frozenset({"kind", "tool", "args", "every_minutes"})
MIN_EVERY = 5
MAX_EVERY = 24 * 60
DENIAL_SOURCE = "flows.poll"

# Closed outcome codes (`FlowPollState.last_outcome`, the `flow.poll` audit).
BASELINE = "baseline"
NO_NEW = "no_new"
STARTED = "started"
POLL_BUSY = "poll_busy"
SUCCESS_OUTCOMES = frozenset({BASELINE, NO_NEW, STARTED})
# A poll that read nothing usable (the read, its shape, or the version).
FAILURE_OUTCOMES = frozenset(
    {
        "poll_truncated",
        "poll_shape",
        "read_refused",
        "read_unavailable",
        "read_failed",
        "unattended_denied",
        "not_pollable",
        "allowlist_drift",
        "not_approved",
    }
)
# Neither: the flow is off or changed, or the run start was refused (the
# items come again next poll).
NEUTRAL_OUTCOMES = frozenset({POLL_BUSY, "throttled", "flow_disabled", "trigger_changed"})
# Phase 21 D7 (ADR-025 decision 4): the provider asked us to wait. Not a
# failure (no failure count, no doubling, no reset): the next claim defers
# the poll to `last_polled_at + FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES`.
POLL_RATE_LIMITED = "poll_rate_limited"
DEFERRED_OUTCOMES = frozenset({POLL_RATE_LIMITED})
OUTCOMES = SUCCESS_OUTCOMES | FAILURE_OUTCOMES | NEUTRAL_OUTCOMES | DEFERRED_OUTCOMES
_START_CODES = frozenset({"flow_disabled", "not_approved", "trigger_changed"})
# The same transient read codes the engine retries (`engine.RETRYABLE_READ_CODES`).
_TRANSIENT_READ_CODES = frozenset({"timeout", "transport_error", "proxy_unavailable"})
_NO_STATE_AUDIT_TTL = 24 * 60 * 60
# PostgreSQL's `lock_not_available`: the `nowait` state-row lock met a holder.
_LOCK_NOT_AVAILABLE = "55P03"


class _Busy(Exception):
    """Another poll of the same flow holds the lock."""


# --- schema -------------------------------------------------------------------


def _has_template(value) -> bool:
    if isinstance(value, dict):
        return any(_has_template(k) or _has_template(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_template(item) for item in value)
    return isinstance(value, str) and ("{{" in value or "}}" in value)


def poll_trigger_problems(trigger: dict, *, read_tools) -> list[tuple[str, str]]:
    """The poll trigger's shape: known keys; `every_minutes` 5..1440; `tool`
    one of the readable tools passed in that declares `poll_items`
    (`not_pollable`); `args` an object of literals only (no template at
    all: `templates_not_allowed`) that the tool's own serializer accepts
    (`invalid_arguments`)."""
    problems = []
    if set(trigger) - POLL_TRIGGER_KEYS:
        problems.append(("trigger", "unknown_keys"))
    every = trigger.get("every_minutes")
    if not isinstance(every, int) or isinstance(every, bool) or not MIN_EVERY <= every <= MAX_EVERY:
        problems.append(("trigger.every_minutes", "out_of_range"))
    tool = trigger.get("tool")
    spec = None
    if not isinstance(tool, str) or tool not in frozenset(read_tools):
        problems.append(("trigger.tool", "unknown_tool"))
    else:
        spec = registry.get_read_tool(tool)
        if spec is None:
            problems.append(("trigger.tool", "unknown_tool"))
        elif spec.poll_items is None:
            problems.append(("trigger.tool", "not_pollable"))
            spec = None
    args = trigger.get("args", {})
    if not isinstance(args, dict):
        problems.append(("trigger.args", "not_an_object"))
    elif _has_template(args):
        problems.append(("trigger.args", "templates_not_allowed"))
    elif spec is not None and _serializer_refuses(spec, args):
        problems.append(("trigger.args", "invalid_arguments"))
    return problems


def _serializer_refuses(spec, args) -> bool:
    serializer = spec.argument_serializer
    if not (isinstance(serializer, type) and issubclass(serializer, serializers.Serializer)):
        return False
    return not serializer(data=args).is_valid()


# --- cursor -------------------------------------------------------------------


def poll_interval(trigger: dict, failures: int = 0) -> timedelta:
    """`every_minutes`, doubled per failure from `FLOWS_POLL_FAILURE_BACKOFF`
    consecutive failures on, never above 24 h."""
    minutes = int(trigger.get("every_minutes") or MAX_EVERY)
    over = failures - settings.FLOWS_POLL_FAILURE_BACKOFF
    if over >= 0:
        minutes = minutes * 2 ** min(over + 1, 16)
    return timedelta(minutes=min(minutes, MAX_EVERY))


def next_poll(trigger: dict, now, failures: int = 0):
    """The next poll moment after `now` (None for any other trigger)."""
    if not isinstance(trigger, dict) or trigger.get("kind") != POLL:
        return None
    return now + poll_interval(trigger, failures)


def rate_limit_until(last_outcome, last_polled_at):
    """When a rate-limited poll may read again (`last_polled_at +
    FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES`), or None when the last outcome
    is not `poll_rate_limited`."""
    if last_outcome != POLL_RATE_LIMITED or last_polled_at is None:
        return None
    return last_polled_at + timedelta(minutes=settings.FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES)


def run_due_polls(now=None) -> int:
    """From the tick, outside any unattended context: claim every enabled
    poll flow whose `next_run_at` is due by advancing it first (a crash
    skips one poll, never repeats it; missed polls are not caught up), then
    dispatch one `poll_flow` task each. Never claims a schedule row.

    Phase 21 D7: when the last poll ended `poll_rate_limited` and
    `until = last_polled_at + FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES` is
    still ahead, the claim only moves `next_run_at` to `until` and
    dispatches nothing (re-claimed once, at `until`; never every tick, never
    twice). A stale rate limit polls as usual. Returns how many polls were
    dispatched."""
    from flows.tasks import poll_flow
    from flows.triggers import approved_trigger

    now = now or timezone.now()
    dispatched = 0
    due = Flow.objects.filter(trigger_kind=POLL, enabled=True, next_run_at__lte=now).values_list(
        "pk", "next_run_at"
    )[:200]
    for flow_id, due_at in due:
        trigger = approved_trigger(Flow(pk=flow_id)) or {}
        failures, last_outcome, last_polled_at = FlowPollState.objects.filter(
            flow_id=flow_id
        ).values_list("failures", "last_outcome", "last_polled_at").first() or (0, "", None)
        until = rate_limit_until(last_outcome, last_polled_at)
        deferred = until is not None and until > now
        following = until if deferred else next_poll(trigger, now, failures or 0)
        claimed = Flow.objects.filter(pk=flow_id, trigger_kind=POLL, next_run_at=due_at).update(
            next_run_at=following
        )
        if not claimed or following is None or deferred:
            continue
        try:
            poll_flow.delay(str(flow_id))
        except Exception:  # noqa: BLE001 -- a lost publish waits for the next claim
            logger.warning("flows.poll_dispatch_failed flow=%s", flow_id)
            continue
        dispatched += 1
    return dispatched


# --- one poll -----------------------------------------------------------------


def source_sha256(tool: str, args: dict) -> str:
    material = json.dumps(
        {"tool": tool, "args": args}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(material.encode()).hexdigest()


def item_digest(source: str, key: str) -> str:
    return hashlib.sha256(f"{source}{key}".encode()).hexdigest()[:32]


def _advisory_key(flow_id) -> int:
    return int(hashlib.sha256(f"flows-poll:{flow_id}".encode()).hexdigest()[:15], 16)


def _lock_not_available(exc) -> bool:
    cause = exc.__cause__
    return _LOCK_NOT_AVAILABLE in (getattr(cause, "sqlstate", None), getattr(cause, "pgcode", None))


def _lock(flow):
    """Inside the poll's transaction: the flow's advisory try-lock, then its
    state row (if any) with `nowait`. Raises `_Busy` when either is held;
    any other database error (a dropped connection, a statement timeout) is
    not "busy" and propagates."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [_advisory_key(flow.pk)])
            if not cursor.fetchone()[0]:
                raise _Busy
    try:
        with transaction.atomic():
            return FlowPollState.objects.select_for_update(nowait=True).filter(flow=flow).first()
    except DatabaseError as exc:
        if _lock_not_available(exc):
            raise _Busy from None
        raise


def _read(flow, spec, args):
    """`(ReadResult, None)` or `(None, closed code)`: one read inside the
    `flowpoll:<id>` context, allowed exactly this tool's two pairs."""
    from flows.engine import literal_argument_text

    name = spec.name
    recorder = DenialRecorder(workspace=flow.workspace, source=DENIAL_SOURCE)
    token = request_id_var.set(f"flowpoll:{flow.pk}")
    try:
        with unattended_run(
            f"flowpoll:{flow.pk}",
            allowed_purposes=frozenset(),
            on_denied=recorder,
            allowed_effects=frozenset({("read_tool", name), ("connector_read", name)}),
        ):
            context = None
            if spec.accepts_context:
                if not spec.flow_context:
                    return None, "read_refused"
                context = registry.ToolCallContext(source_text=literal_argument_text(args))
            try:
                result = registry.run_read_tool(
                    spec,
                    workspace=flow.workspace,
                    actor=flow.workspace.owner,
                    args=dict(args),
                    channel=CHANNEL_FLOW,
                    context=context,
                )
            except registry.ReadToolError as exc:
                code = getattr(exc, "code", None)
                if code in _TRANSIENT_READ_CODES:
                    return None, "read_unavailable"
                if code == "rate_limited" and getattr(exc, "upstream", False):
                    # Phase 21 D7: the provider asked us to wait -- deferred,
                    # not a failure. Friday's own local limiter keeps the
                    # Phase 20 outcome (`read_refused`) below.
                    return None, POLL_RATE_LIMITED
                return None, "read_refused"
            except UnattendedDenied:
                return None, "unattended_denied"
            except Exception:  # noqa: BLE001 -- a tool's own failure is a closed code
                return None, "read_failed"
            return result, None
    finally:
        request_id_var.reset(token)
        recorder.flush()


def extract_items(result, poll_items):
    """`([(key, item), ...], None)` in result order, or `(None, code)`.
    A read that was cut is `poll_truncated`; no reduced structure for any
    other reason (Phase 21 D7: formerly also `poll_truncated`), a missing
    list, a non-object item or an item without the key field is
    `poll_shape`. An item whose key is empty (e.g. a feed entry whose link
    was unsafe and dropped) cannot be identified and is skipped."""
    if result is not None and result.truncated:
        return None, "poll_truncated"
    if result is None or result.structured is None:
        return None, "poll_shape"
    node = result.structured
    for part in poll_items.list_path.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    if not isinstance(node, list):
        return None, "poll_shape"
    items = []
    for item in node:
        if not isinstance(item, dict) or poll_items.key not in item:
            return None, "poll_shape"
        key = item[poll_items.key]
        if isinstance(key, bool) or not isinstance(key, str | int):
            return None, "poll_shape"
        if key == "":
            continue
        items.append((str(key), item))
    return items, None


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def _created(value):
    """An aware datetime from an ISO-8601 string, else None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _skip_reason(state, poll_items, item):
    """Phase 21 D7 (ADR-025 decision 5), only for a read whose `PollItems`
    names a `created_field`: `"undated"` for an empty or unparseable
    creation time (fail closed), `"old"` for an item created before the
    baseline minus `FLOWS_POLL_CREATED_SKEW_S` (it slid into the window; it
    is not new), else None (it may fire)."""
    field = getattr(poll_items, "created_field", "") if poll_items is not None else ""
    if not field:
        return None
    created = _created(item.get(field))
    if created is None:
        return "undated"
    baseline = state.baselined_at
    skew = timedelta(seconds=settings.FLOWS_POLL_CREATED_SKEW_S)
    if baseline is not None and created < baseline - skew:
        return "old"
    return None


def _new_items(state, source, keyed, poll_items=None):
    """The unseen items in result order: at most `FLOWS_POLL_MAX_ITEMS`,
    scrubbed, and within `FLOWS_POLL_INPUT_MAX_BYTES` (the first item is
    always taken -- it is bounded by the read's own result cap -- so a poll
    always makes progress). Returns `(items, digests, skipped, undated)`:
    `skipped` are the digests of unseen items the `created_field` guard
    marks seen without firing, `undated` how many of them had no usable
    creation time."""
    from flows.engine import _scrubbed

    seen = set(state.seen or [])
    items, digests, skipped = [], [], []
    undated = 0
    for key, item in keyed:
        digest = item_digest(source, key)
        if digest in seen or digest in digests or digest in skipped:
            continue
        reason = _skip_reason(state, poll_items, item)
        if reason is not None:
            skipped.append(digest)
            undated += reason == "undated"
            continue
        if len(items) >= settings.FLOWS_POLL_MAX_ITEMS:
            break
        clean = _scrubbed(item)
        if items and _size([*items, clean]) > settings.FLOWS_POLL_INPUT_MAX_BYTES:
            break
        items.append(clean)
        digests.append(digest)
    return items, digests, skipped, undated


def _capped(digests):
    return list(digests)[-settings.FLOWS_POLL_SEEN_MAX :]


def _refreshed(seen, present, added=()):
    """The seen list with every digest still in the current result (`present`,
    in result order) moved to the newest end, then the `added` ones, capped.
    The cap drops the oldest first, so an item the read keeps returning is
    never evicted while it is still in the read's window and never fires
    again however many new items pass it."""
    known = set(seen or [])
    tail = list(dict.fromkeys([*(d for d in present if d in known), *added]))
    moved = set(tail)
    return _capped([d for d in seen or [] if d not in moved] + tail)


def _baseline(flow, state, source, keyed, now):
    digests = list(dict.fromkeys(item_digest(source, key) for key, _ in keyed))
    if state is None:
        return FlowPollState.objects.create(
            workspace=flow.workspace,
            flow=flow,
            source_sha256=source,
            seen=_capped(digests),
            baselined_at=now,
        )
    state.source_sha256 = source
    state.seen = _capped(digests)
    state.baselined_at = now
    state.save(update_fields=["source_sha256", "seen", "baselined_at", "updated_at"])
    return state


def _first(key, ttl) -> bool:
    try:
        return bool(cache.add(key, 1, timeout=ttl))
    except Exception:  # noqa: BLE001 -- any cache backend error
        return False


def _finish(flow, state, now, outcome, *, tool="", run=None, items=0, skipped_undated=0):
    """Record the outcome on the state (when there is one) and audit
    `flow.poll` only when a run started, the outcome changed or (Phase 21
    D7) undated items were skipped -- `skipped_undated` (a count, never an
    item) is in the metadata only when non-zero, so earlier rows keep their
    shape. Without a state (a failed first poll) the change is tracked by
    a cache key, once per flow, outcome and day. A deferred outcome
    (`poll_rate_limited`) neither counts as a failure nor resets the
    count.

    A rate-limited *first* poll (no state yet) creates a state row that
    only records the deferral (`source_sha256=""`, nothing seen, never
    baselined), so `run_due_polls` defers it like any other; the next
    successful read baselines it (its source differs)."""
    if state is None and outcome == POLL_RATE_LIMITED:
        state = FlowPollState.objects.create(
            workspace=flow.workspace,
            flow=flow,
            source_sha256="",
            seen=[],
            baselined_at=None,
            last_polled_at=now,
            last_outcome=outcome,
        )
        changed = True
    elif state is not None:
        changed = state.last_outcome != outcome
        state.last_polled_at = now
        state.last_outcome = outcome
        if outcome in SUCCESS_OUTCOMES:
            state.failures = 0
        elif outcome in FAILURE_OUTCOMES:
            state.failures += 1
        state.save(update_fields=["last_polled_at", "last_outcome", "failures", "updated_at"])
    else:
        day = now.strftime("%Y%m%d")
        changed = _first(f"flows:poll:{flow.pk}:{outcome}:{day}", _NO_STATE_AUDIT_TTL)
    if run is not None or changed or skipped_undated:
        metadata = {"outcome": outcome, "tool": tool, "items": items}
        if run is not None:
            metadata["run"] = str(run.pk)
        if skipped_undated:
            metadata["skipped_undated"] = int(skipped_undated)
        record_audit(
            action="flow.poll",
            actor=None,
            actor_type=AuditLog.ActorType.SYSTEM,
            workspace=flow.workspace,
            resource=flow,
            metadata=metadata,
        )
    return outcome


def _poll_locked(flow, state, now):
    from flows import engine, services

    version = (
        FlowVersion.objects.filter(flow_id=flow.pk, status=FlowVersion.Status.APPROVED)
        .order_by("-number")
        .first()
    )
    if not flow.enabled or flow.deleted_at is not None:
        return _finish(flow, state, now, "flow_disabled")
    if version is None:
        return _finish(flow, state, now, "not_approved")
    trigger = version.definition.get("trigger") or {}
    if trigger.get("kind") != POLL:
        return _finish(flow, state, now, "trigger_changed")
    tool = str(trigger.get("tool") or "")
    try:
        stored = engine.verified_allowlist(version.pk)
    except engine._VersionRefused as exc:
        return _finish(flow, state, now, exc.code, tool=tool)
    spec = registry.get_read_tool(tool)
    if spec is None or spec.poll_items is None:
        return _finish(flow, state, now, "not_pollable", tool=tool)
    if not any(
        entry.get("effect") == "read_tool" and entry.get("subject") == tool and entry.get("poll")
        for entry in stored
    ):
        return _finish(flow, state, now, "allowlist_drift", tool=tool)
    args = trigger.get("args") or {}
    source = source_sha256(tool, args)
    result, code = _read(flow, spec, args)
    if code is None:
        keyed, code = extract_items(result, spec.poll_items)
    if code is not None:
        return _finish(flow, state, now, code, tool=tool)
    if state is None or state.source_sha256 != source:
        state = _baseline(flow, state, source, keyed, now)
        return _finish(flow, state, now, BASELINE, tool=tool)
    items, digests, skipped, undated = _new_items(state, source, keyed, spec.poll_items)
    present = [item_digest(source, key) for key, _ in keyed]
    if not items:
        refreshed = _refreshed(state.seen, present, skipped)
        if refreshed != state.seen:
            state.seen = refreshed
            state.save(update_fields=["seen", "updated_at"])
        return _finish(flow, state, now, NO_NEW, tool=tool, skipped_undated=undated)
    # The context is closed: the run starts outside it (a poll never starts
    # a run from inside an unattended context), in this transaction.
    try:
        run = services.start_unattended_run(
            flow,
            trigger_kind=FlowRun.TriggerKind.POLL,
            run_input={"items": items, "count": len(items), "tool": tool},
        )
    except services.FlowsThrottled:
        return _finish(flow, state, now, "throttled", tool=tool)
    except services.FlowsError as exc:
        code = exc.code if exc.code in _START_CODES else "not_approved"
        return _finish(flow, state, now, code, tool=tool)
    state.seen = _refreshed(state.seen, present, [*skipped, *digests])
    state.save(update_fields=["seen", "updated_at"])
    return _finish(
        flow,
        state,
        now,
        STARTED,
        tool=tool,
        run=run,
        items=len(items),
        skipped_undated=undated,
    )


def poll(flow_id, now=None) -> str:
    """One poll of one flow (the `poll_flow` task). Returns its closed
    outcome. Everything -- the state lock, the read, the run start and the
    seen update -- happens in one transaction."""
    now = now or timezone.now()
    flow = Flow.objects.select_related("workspace__owner").filter(pk=flow_id).first()
    if flow is None:
        return "flow_disabled"
    try:
        with transaction.atomic():
            state = _lock(flow)
            return _poll_locked(flow, state, now)
    except _Busy:
        logger.info("flows.poll_busy flow=%s", flow_id)
        return POLL_BUSY


def last_stateless_failure(flow) -> str:
    """For a poll flow without a state row (it never baselined, or the owner
    reset it since): the closed failure code of its latest `flow.poll`
    audit row, or "" when that row is not a failure or a reset came after
    it. State-less outcomes are audited once per flow, outcome and day, so
    this is the latest *new* failure code that day. The flow detail view
    only (one query, walking the audit's `(action, created_at)` index
    newest first), never the list."""
    row = (
        AuditLog.objects.filter(
            workspace_id=flow.workspace_id,
            action__in=("flow.poll", "flow.poll_reset"),
            resource_type=flow._meta.label_lower,
            resource_id=str(flow.pk),
        )
        .order_by("-created_at")
        .values_list("action", "metadata")
        .first()
    )
    if row is None or row[0] != "flow.poll":
        return ""
    outcome = (row[1] or {}).get("outcome")
    return outcome if outcome in FAILURE_OUTCOMES else ""


def reset(flow) -> bool:
    """Owner reset (through `services.reset_poll`): forget what was seen, so
    the next poll baselines again. Returns whether there was a state."""
    deleted, _ = FlowPollState.objects.filter(flow=flow, workspace=flow.workspace).delete()
    return bool(deleted)


def seen_window_problems() -> list[str]:
    """Every pollable read whose largest list does not fit ten times into
    `FLOWS_POLL_SEEN_MAX` (the boot check and preflight `flows_polls`): an
    item still inside the read's window could fall out of the seen set and
    fire again."""
    problems = []
    for name in registry.list_read_tool_names():
        spec = registry.get_read_tool(name)
        if spec is None or spec.poll_items is None:
            continue
        if settings.FLOWS_POLL_SEEN_MAX < 10 * spec.poll_items.max_items:
            problems.append(f"{name} (max_items {spec.poll_items.max_items})")
    return problems

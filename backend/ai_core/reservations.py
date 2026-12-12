"""Budget reservations committed before the network (Phase 19 D4, ADR-023).

Every write to the attempt row of a METERED attempt goes through
`settings.AI_RESERVATION_DB_ALIAS` (default `ai_reservations`, an autocommit
copy of `default`; tests point it back at `default`) -- the reserve insert,
the final update after the call and the `finally` close -- never through
`default`. So a caller's open atomic block on `default` can neither hide an
attempt's cost from the next attempt's budget check nor, by rolling back,
leave a row stuck `in_flight`: the attempt row commits on its own (the money
was spent either way).

`reserve()` is one short transaction on the alias:
`SET LOCAL lock_timeout = '2s'` (it can never wait forever behind a caller
holding `FOR UPDATE` on a row the insert must key-share, e.g. the
workspace), one transaction-scoped advisory lock per covering budget
(sorted by name: no deadlock), the spend re-read on the alias, and the
attempt row inserted with `estimated_cost = estimate`, `success=False`,
`error_type="in_flight"` -- then COMMIT, which releases the locks. No lock
is ever held across the provider call. A lock timeout raises
`ReservationUnavailable("budget_unavailable")`; any other database failure
(the alias cannot connect, the transaction errors) raises
`ReservationUnavailable("reservation")` -- the gateway then does NOT send
that attempt (fail closed).

`close()` writes the attempt's outcome onto the same row, on the alias, in
autocommit. `close_stale()` is the beat's sweep: a row left `in_flight` by a
lost worker keeps its estimate (conservative) and becomes `lost`.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, connections, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from ai_core import budgets
from ai_core.models import ModelUsage

logger = logging.getLogger(__name__)

IN_FLIGHT = "in_flight"
LOST = "lost"
LOCK_TIMEOUT = "2s"
_LOCK_PREFIX = "friday.ai_budget:"
# Postgres SQLSTATE 55P03 lock_not_available (lock_timeout expired).
_LOCK_NOT_AVAILABLE = "55P03"


class ReservationUnavailable(Exception):  # noqa: N818 -- a skip reason, not a crash
    """The reserve step could not run: `reason` is `"budget_unavailable"`
    (lock timeout) or `"reservation"` (the alias is down / errored)."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def alias():
    return getattr(settings, "AI_RESERVATION_DB_ALIAS", "") or "default"


def _sqlstate(exc):
    for candidate in (exc, getattr(exc, "__cause__", None)):
        state = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if state:
            return state
    return ""


def reserve(*, budget_rows, estimate, session, fields):
    """Reserve one metered attempt. Returns `(row, None)` -- the committed
    `in_flight` attempt row, read through the alias -- or `(None, refusal)`
    when `estimate` would break a covering window (nothing written).
    `fields` are the row's ModelUsage fields (ids, purpose, call_id,
    attempt, routing reason, context report)."""
    db = alias()
    try:
        with transaction.atomic(using=db):
            with connections[db].cursor() as cursor:
                cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                for name in sorted({budget.name for budget in budget_rows}):
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtext(%s))", [_LOCK_PREFIX + name]
                    )
            refusal = budgets.refusal_for(budget_rows, estimate=estimate, session=session, using=db)
            if refusal is not None:
                return None, refusal
            row = ModelUsage.objects.using(db).create(
                **fields,
                estimated_cost=estimate,
                success=False,
                error_type=IN_FLIGHT,
                is_final=False,
            )
    except DatabaseError as exc:
        if _sqlstate(exc) == _LOCK_NOT_AVAILABLE:
            logger.warning("ai_core: budget reservation lock timed out (%s)", fields.get("purpose"))
            raise ReservationUnavailable("budget_unavailable") from exc
        logger.warning("ai_core: budget reservation unavailable: %s", type(exc).__name__)
        raise ReservationUnavailable("reservation") from exc
    return row, None


def reserve_unbudgeted(*, estimate, fields):
    """The fallback for a purpose NO active budget covers, when `reserve()`
    on the alias was unavailable (e.g. the row's workspace or user is still
    uncommitted inside the caller's atomic block, so the alias's connection
    cannot see it): the same `in_flight` row, written on `default` inside a
    savepoint -- no lock (no cap to protect), no `lock_timeout` (it would
    outlive the savepoint in the caller's transaction). The row then shares
    the caller's transaction: its rollback removes it. Raises
    `ReservationUnavailable("reservation")` when that fails too."""
    try:
        with transaction.atomic(using="default"):
            return ModelUsage.objects.using("default").create(
                **fields,
                estimated_cost=estimate,
                success=False,
                error_type=IN_FLIGHT,
                is_final=False,
            )
    except DatabaseError as exc:
        logger.warning("ai_core: unbudgeted reservation unavailable: %s", type(exc).__name__)
        raise ReservationUnavailable("reservation") from exc


def close(row, update_fields, *, using=None):
    """Persist `update_fields` of `row` (already set on the instance) on
    `using` (default: the alias, in autocommit; `default` for an unbudgeted
    fallback row, in a savepoint). The instance is then marked as a
    `default` row so callers relate it and save it like any other (same
    database)."""
    db = using or alias()
    with transaction.atomic(using=db):
        row.save(using=db, update_fields=[*update_fields, "updated_at"])
    row._state.db = "default"
    return row


def close_stale(*, older_than_minutes=None, now=None):
    """Mark every `in_flight` row older than the cutoff `lost` (estimate
    kept), on the alias. A lost row becomes its call's final row when the
    call has none (the worker died mid-call), so the call is still counted.
    Returns the number of rows closed."""
    minutes = older_than_minutes or getattr(settings, "AI_STALE_ATTEMPT_MINUTES", 20)
    cutoff = (now or timezone.now()) - timedelta(minutes=minutes)
    db = alias()
    manager = ModelUsage.objects.using(db)
    stale = list(
        manager.filter(error_type=IN_FLIGHT, created_at__lt=cutoff).values_list("pk", flat=True)
    )
    if not stale:
        return 0
    closed = manager.filter(pk__in=stale, error_type=IN_FLIGHT).update(
        error_type=LOST, success=False, updated_at=timezone.now()
    )
    has_final = manager.filter(call_id=OuterRef("call_id"), is_final=True)
    (
        manager.filter(pk__in=stale, error_type=LOST, call_id__isnull=False)
        .exclude(Exists(has_final))
        .update(is_final=True)
    )
    return closed

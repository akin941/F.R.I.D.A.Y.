"""Gateway-enforced spending caps (Phase 6 A3, ADR-003 amendment 2026-11-20).

The gateway calls `find_refusal()` at the top of every entry point, BEFORE
provider selection: a refused call reaches no adapter and writes exactly one
`ModelUsage` row (`error_type="budget_exceeded"`, cost 0) -- written by the
gateway, the single usage writer.

A call is refused when a covering, active `AIBudget` has a limit for a
window and the call could add cost (`priced`) and either the window is
already spent (`spent >= limit`) or the call's own pre-call estimate would
push it over (`spent + estimate > limit`). A call whose every candidate
provider is unpriced (local Whisper/Piper/Ollama, the fake) is never
refused -- local cost-0 calls never trip a cap (A3), even in an exhausted
window.

Phase 19 D4 (ADR-023) closes the former residual ("two concurrent calls can
both pass"): this entry check stays, and every METERED attempt is checked
again at its own worst-case estimate inside `ai_core.reservations.reserve`
(advisory lock per covering budget, spend re-read on the reservation alias,
the attempt row inserted `in_flight` at that estimate and committed before
the provider call), so `spent()` -- which sums every row, `in_flight`
reservations included -- can no longer be overtaken by a concurrent call or
by the later attempts of the same call. What remains is a reported or
lookup-corrected cost above the estimate (preflight `ai_budget_overrun`
grades it as a "correction").

The same primitive later carries ADR-012's learning caps: add an
`AIBudget` row covering those purposes.

Phase 23 D3: a budget whose `purposes` is `["*"]` (the `total_monthly` row)
covers every gateway call. `covers()` is the one rule; `spent()` sums by the
same rule. External CLI runs (`EXTERNAL_PURPOSES`) use other keys and have
their own caps, so `*` leaves out exactly those three. A guard that wants a
purpose's own cap asks `named_budgets_for()`, which ignores `*`.
"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from ai_core.models import AIBudget, ModelUsage

ZERO = Decimal("0")
SESSION_KEY = "budget_session"
ALL_PURPOSES = "*"
TOTAL_BUDGET_NAME = "total_monthly"
DEFAULT_TOTAL_MONTHLY_USD = Decimal("10")
# Usage rows written by `record_external_usage` (harness CLI runs). Named one
# by one: `harness.briefing`, `.diff_summary` and `.review_summary` are gateway
# calls and count.
EXTERNAL_PURPOSES = frozenset({"harness.discovery", "harness.implementation", "harness.review"})


@dataclass(frozen=True)
class BudgetRefusal:
    budget: str
    window: str
    limit: Decimal
    spent: Decimal
    estimate: Decimal

    def report(self):
        """A content-free `context_report["budget"]` entry (amounts as
        strings: JSON has no Decimal)."""
        return {
            "name": self.budget,
            "window": self.window,
            "limit_usd": str(self.limit),
            "spent_usd": str(self.spent),
            "estimate_usd": str(self.estimate),
        }


def parse_usd(value):
    """`value` as a non-negative amount the budget columns can hold exactly
    (4 decimals, below 1,000,000), or None."""
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not amount.is_finite() or not 0 <= amount < 1_000_000:
        return None
    return amount if amount == amount.quantize(Decimal("0.0001")) else None


def default_total_monthly_usd():
    """The seed value of `total_monthly`. An empty or unreadable setting is
    the default 10 USD: this row must never be created without a limit."""
    amount = parse_usd(getattr(settings, "AI_BUDGET_TOTAL_MONTHLY_USD", ""))
    return DEFAULT_TOTAL_MONTHLY_USD if amount is None else amount


def covers(budget, purpose):
    """Does `budget` cover `purpose`? Named in its `purposes`, or -- for a
    `*` budget -- any purpose that is not an external CLI run's."""
    purposes = budget.purposes or []
    return purpose in purposes or (ALL_PURPOSES in purposes and purpose not in EXTERNAL_PURPOSES)


def covered_rows(budget, rows):
    """The `ModelUsage` queryset `rows` narrowed to what `budget` covers
    (`covers()` as a filter)."""
    purposes = list(budget.purposes or [])
    if ALL_PURPOSES in purposes:
        return rows.exclude(purpose__in=EXTERNAL_PURPOSES.difference(purposes))
    return rows.filter(purpose__in=purposes)


def budgets_for(purpose, using=None):
    """Active budgets that cover `purpose`."""
    return [
        budget
        for budget in (AIBudget.objects.using(using) if using else AIBudget.objects).filter(
            is_active=True
        )
        if covers(budget, purpose)
    ]


def named_budgets_for(purpose):
    """Active budgets that name `purpose`; a `["*"]` budget never counts.

    For guards that ask "does this purpose have its own cap?" (preflight's
    budget rows, `voice_eval`): `total_monthly` covers everything, so with
    `budgets_for()` they could never fail, and one runaway purpose could
    spend the whole month. Enforcement uses `budgets_for()`."""
    return [b for b in budgets_for(purpose) if ALL_PURPOSES not in b.purposes]


def window_start(window, now=None):
    now = timezone.localtime(now or timezone.now())
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if window == "daily":
        return day
    if window == "monthly":
        return day.replace(day=1)
    raise ValueError(window)


def spent(budget, window, *, session="", now=None, using=None):
    """Sum of `ModelUsage.estimated_cost` over the budget's purposes in the
    window. The session window counts rows tagged with `session` (the
    gateway stores it as `context_report["budget_session"]`), at most 1 day
    back so the lookup stays index-bounded."""
    manager = ModelUsage.objects.using(using) if using else ModelUsage.objects
    rows = covered_rows(budget, manager.all())
    if window == "session":
        rows = rows.filter(
            created_at__gte=(now or timezone.now()) - timedelta(days=1),
            **{f"context_report__{SESSION_KEY}": session},
        )
    else:
        rows = rows.filter(created_at__gte=window_start(window, now))
    return rows.aggregate(total=Sum("estimated_cost"))["total"] or ZERO


def _windows(budget, session):
    if budget.session_limit_usd is not None and session:
        yield "session", budget.session_limit_usd
    if budget.daily_limit_usd is not None:
        yield "daily", budget.daily_limit_usd
    if budget.monthly_limit_usd is not None:
        yield "monthly", budget.monthly_limit_usd


def windows(budget, session=""):
    """`(window, limit)` pairs this budget caps (session only with a key)."""
    return list(_windows(budget, session))


def refusal_for(budget_rows, *, estimate, session="", using=None):
    """The first window of `budget_rows` that `estimate` would break given
    the spend on `using` (the reservation alias), or None. Shared by the
    entry check's semantics and the per-attempt reservation."""
    for budget in budget_rows:
        for window, limit in _windows(budget, session):
            already = spent(budget, window, session=session, using=using)
            if already >= limit or already + estimate > limit:
                return BudgetRefusal(
                    budget=budget.name,
                    window=window,
                    limit=limit,
                    spent=already,
                    estimate=estimate,
                )
    return None


def find_refusal(purpose, *, estimate=ZERO, priced=False, session="", free_first=False):
    """The first cap this call would break, or None. `priced`: could the
    call cost anything at all (some candidate provider has a non-zero
    price)? `estimate`: the call's worst-case pre-call cost (0 when it
    cannot be known before the call, e.g. chat tokens). A session window
    applies only to calls that carry a `session` key.

    `free_first`: the row that will be tried first costs nothing. A `["*"]`
    budget covers every call, so once it is spent it must not stop local work
    only because a paid row stands behind the local one; it is skipped here,
    and the per-attempt reservation still refuses the paid row. A budget that
    names its purposes refuses such a call, as it always did."""
    if not priced and estimate <= 0:
        return None
    for budget in budgets_for(purpose):
        if free_first and ALL_PURPOSES in budget.purposes:
            continue
        for window, limit in _windows(budget, session):
            already = spent(budget, window, session=session)
            if already >= limit or already + estimate > limit:
                return BudgetRefusal(
                    budget=budget.name,
                    window=window,
                    limit=limit,
                    spent=already,
                    estimate=estimate,
                )
    return None


@dataclass(frozen=True)
class BudgetUsage:
    """One active budget window's usage (a read for the `ai_core.budgets`
    probe, Phase 12 D1): numbers and the budget's name only."""

    budget_id: object
    name: str
    window: str
    limit: Decimal
    spent: Decimal

    @property
    def percent(self) -> int:
        if self.limit <= 0:
            return 100
        return int((self.spent / self.limit) * 100)


def usage_at_or_above(percent, *, now=None):
    """Every active budget's daily/monthly window whose spend is at least
    `percent` % of its limit, by name then window. Reads only."""
    rows = []
    for budget in AIBudget.objects.filter(is_active=True).order_by("name"):
        for window, limit in _windows(budget, ""):
            usage = BudgetUsage(
                budget_id=budget.pk,
                name=budget.name,
                window=window,
                limit=limit,
                spent=spent(budget, window, now=now),
            )
            if usage.percent >= percent:
                rows.append(usage)
    return rows

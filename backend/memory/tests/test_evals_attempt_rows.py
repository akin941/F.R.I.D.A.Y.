"""Phase 19 D2 readers in the memory eval runner: with one `ModelUsage` row
per provider attempt, eval spend sums every row (a failed attempt's cost is
real spend) while `compression_totals` counts each call once (the gateway
writes the compression block on the final row only)."""

import uuid
from decimal import Decimal

import pytest

from ai_core.models import ModelUsage
from memory.evals.runner import ANSWER_PURPOSE, compression_totals, db_month_spend, run_spend

pytestmark = pytest.mark.django_db


def _row(run_id, *, cost, final, arm="b", compression=None, purpose=ANSWER_PURPOSE, call_id=None):
    report = {"eval_run_id": str(run_id), "eval_arm": arm}
    if compression is not None:
        report["compression"] = compression
    return ModelUsage.objects.create(
        purpose=purpose,
        estimated_cost=Decimal(cost),
        success=final,
        is_final=final,
        attempt=2 if final else 1,
        call_id=call_id,
        context_report=report,
    )


def test_eval_spend_counts_every_attempt_row(settings):
    settings.AI_LEARNING_EVAL_PURPOSES = (ANSWER_PURPOSE,)
    run_id = uuid.uuid4()
    call_id = uuid.uuid4()
    _row(run_id, cost="0.010000", final=False, call_id=call_id)
    _row(run_id, cost="0.020000", final=True, call_id=call_id)
    _row(uuid.uuid4(), cost="1.000000", final=True)  # another run
    assert run_spend(run_id) == Decimal("0.030000")
    assert run_spend(run_id, arm="b") == Decimal("0.030000")
    assert run_spend(run_id, arm="a") == Decimal("0")
    assert db_month_spend() == Decimal("1.030000")


def test_compression_totals_count_each_call_once():
    run_id = uuid.uuid4()
    block = {"applied": True, "pre_tokens": 100, "post_tokens": 40}
    call_id = uuid.uuid4()
    # A stray block on a non-final attempt row must never be counted.
    _row(run_id, cost="0", final=False, compression=block, call_id=call_id)
    _row(run_id, cost="0", final=True, compression=block, call_id=call_id)
    _row(run_id, cost="0", final=True, compression={"applied": False, "pre_tokens": 7})
    assert compression_totals(run_id, "b") == (107, 40, 1)

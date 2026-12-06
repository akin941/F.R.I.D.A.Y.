"""Gateway background jobs. Autodiscovered by `config.celery`.

`correct_usage_cost` (Phase 6 A1/A3, ADR-003 amendment 2026-11-20): an
audio call whose response carried no cost (OpenRouter `/audio/speech`
returns raw bytes) was recorded with the provider row's configured-price
estimate and its `generation_id`. This task asks the provider's generation
lookup for the real figure and rewrites that same row's `estimated_cost`
-- it never creates a second `ModelUsage` row. Since Phase 19 (D3) chat and
embedding rows are corrected the same way.

`close_stale_attempts` (Phase 19 D4): the stale-reservation beat.
"""

import logging
from decimal import Decimal

from celery import shared_task
from django.db import transaction

from ai_core import reservations
from ai_core.adapters import AdapterError, get_adapter
from ai_core.models import ModelUsage

logger = logging.getLogger(__name__)

# OpenRouter's generation stats can lag the response by a few seconds.
COST_LOOKUP_MAX_RETRIES = 5
COST_LOOKUP_RETRY_SECONDS = 30


class CostNotYetAvailable(Exception):  # noqa: N818 -- a state, not an error
    pass


def apply_cost_correction(usage_id):
    """One lookup attempt. Returns `"corrected"`, `"skipped"` (row gone,
    already corrected or not correctable) or raises `CostNotYetAvailable`
    / `AdapterError` for the Celery wrapper to retry. Idempotent: only a
    row still marked `cost_source="configured_price"` is touched."""
    usage = ModelUsage.objects.select_related("provider").filter(pk=usage_id).first()
    if usage is None or usage.provider is None:
        return "skipped"
    report = usage.context_report or {}
    generation_id = report.get("generation_id")
    if report.get("cost_source") != "configured_price" or not generation_id:
        return "skipped"
    # Phase 19 D6: the lookup uses the key slot the attempt itself used (the
    # row records only its index), so a pooled call is looked up with the
    # same key; slot 0 builds the adapter exactly as before.
    slot = report.get("key_slot")
    if isinstance(slot, int) and not isinstance(slot, bool) and slot > 0:
        adapter = get_adapter(usage.provider, key_slot=slot)
    else:
        adapter = get_adapter(usage.provider)
    cost = adapter.generation_cost(generation_id)
    if cost is None:
        raise CostNotYetAvailable
    # Phase 19 D4: the row of a metered attempt is written only through the
    # reservation alias (in its own short transaction), like every other
    # write to it.
    db = reservations.alias()
    with transaction.atomic(using=db):
        locked = ModelUsage.objects.using(db).select_for_update().get(pk=usage_id)
        report = dict(locked.context_report or {})
        if report.get("cost_source") != "configured_price":
            return "skipped"
        # Phase 19 D3: every corrected row type (chat, embedding, audio)
        # keeps the figure it held before, next to `reserved_estimate_usd`.
        report["estimated_cost_before_correction"] = str(locked.estimated_cost)
        report["cost_source"] = "provider_lookup"
        locked.context_report = report
        locked.estimated_cost = Decimal(cost).quantize(Decimal("0.000001"))
        locked.save(using=db, update_fields=["context_report", "estimated_cost", "updated_at"])
    return "corrected"


@shared_task
def close_stale_attempts():
    """Phase 19 D4 (beat, every 5 min): a metered attempt row still
    `in_flight` after `AI_STALE_ATTEMPT_MINUTES` (20) belongs to a lost
    worker -- close it `lost`, keeping its reserved estimate (conservative),
    on the reservation alias. No model call."""
    return reservations.close_stale()


@shared_task(bind=True, max_retries=COST_LOOKUP_MAX_RETRIES)
def correct_usage_cost(self, usage_id):
    try:
        return apply_cost_correction(usage_id)
    except CostNotYetAvailable as exc:
        raise self.retry(countdown=COST_LOOKUP_RETRY_SECONDS, exc=exc) from exc
    except AdapterError as exc:
        if exc.retryable:
            raise self.retry(countdown=COST_LOOKUP_RETRY_SECONDS, exc=exc) from exc
        logger.warning("ai_core: cost lookup for usage %s failed: %s", usage_id, exc.error_type)
        return "failed"

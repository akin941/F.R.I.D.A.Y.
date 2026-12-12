"""Workshop worker tasks (Phase 7 brief D6, D10): the call runner, the
lost-call sweep and the daily retention.

Task names are the pack label (`workshop.tasks.*`), the names the
composition root's beat entries use (`config/celery.py`)."""

from celery import shared_task
from django.conf import settings

from apps.modules.workshop import builder, drafts, references, services

# D6: a paid call is never redelivered (`acks_late=False`: a worker crash
# loses the message and the sweep marks the call lost) and its soft time
# limit stays below the lost-call timeout (boot refuses a timeout under
# 120 s), so the sweep only ever finds a call whose worker is gone.
CALL_SOFT_TIME_LIMIT = int(settings.WORKSHOP_CALL_TIMEOUT_S) - 60
CALL_TIME_LIMIT = int(settings.WORKSHOP_CALL_TIMEOUT_S) - 30


@shared_task(
    name="workshop.tasks.run_call",
    acks_late=False,
    soft_time_limit=CALL_SOFT_TIME_LIMIT,
    time_limit=CALL_TIME_LIMIT,
)
def run_call(call_id):
    """Run one `pending` Workshop call at most once (compare-and-set
    `pending -> running`; anything else is a no-op)."""
    call = builder.run_call(call_id)
    return {"status": call.status if call is not None else None}


@shared_task(name="workshop.tasks.sweep_calls")
def sweep_calls():
    """Beat (every minute): lost calls fail `workshop_call_lost` and are
    never re-run; a lost dispatch is re-published once. Phase 7b D4: voice
    drafts that stopped being live a day ago are deleted (retention)."""
    redispatched, lost = builder.sweep_calls()
    swept = drafts.sweep_drafts()
    return {"redispatched": redispatched, "lost": lost, "drafts_deleted": swept}


@shared_task(name="workshop.tasks.retention")
def retention():
    """Beat (daily, 04:45 local): unsaved builds past
    WORKSHOP_UNSAVED_RETENTION_DAYS move to the trash (never deleted here);
    trashed builds past TRASH_RETENTION_DAYS are purged with their versions
    and calls. No model call; ModelUsage rows are never deleted. Phase 7b
    D8: pictures no call used move to the trash after
    WORKSHOP_REFERENCE_UNATTACHED_HOURS; trashed pictures are purged after
    TRASH_RETENTION_DAYS (a build's pictures go with the build)."""
    expired = services.expire_unsaved_builds()
    purged = services.purge_expired_trashed_builds()
    references_expired = references.expire_unattached()
    references_purged = references.purge_expired()
    return {
        "expired": expired,
        "purged": purged,
        "references_expired": references_expired,
        "references_purged": references_purged,
    }

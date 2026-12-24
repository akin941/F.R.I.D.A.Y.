"""Phase 19 D7: the worker side of `image_generate` -- the run itself, the
recovery sweep and the daily retention (ADR-009). No task here creates a
card; the retention sweep moves images to the trash and purges trashed ones
past TRASH_RETENTION_DAYS."""

import logging

from celery import shared_task

from core.unattended import deny_if_unattended
from media import image_generate, services

logger = logging.getLogger(__name__)


@shared_task(soft_time_limit=420, time_limit=480)
def run_image_job(job_id):
    """Claim a `pending` approved `image_generate` job and run it once. A
    no-op for anything not `pending`. Never inside an unattended run
    (raised, not swallowed)."""
    deny_if_unattended("image_generate")
    try:
        image_generate.run(job_id)
    except Exception:
        logger.exception("Unexpected failure in image job %s", job_id)


@shared_task(name="media.tasks.recover_image_jobs")
def recover_image_jobs():
    """Beat (every minute): lost dispatches re-published (never started),
    lost workers `unknown_outcome` (never run again)."""
    redispatched, lost = image_generate.recover_jobs()
    return {"redispatched": redispatched, "unknown_outcome": lost}


@shared_task(name="media.tasks.retention")
def retention():
    """Beat (daily): un-kept images past IMAGE_RETENTION_DAYS move to the
    trash (never deleted here); trashed images past TRASH_RETENTION_DAYS are
    purged. Phase 7b D10: reference images no card or unfinished job needs
    move to the trash after IMAGE_REFERENCE_RETENTION_DAYS and are purged
    the same way (a job keeps its `reference_sha256` and its image)."""
    expired = services.expire_images()
    purged = services.purge_expired_trashed_images()
    references_expired = services.expire_references()
    references_purged = services.purge_expired_trashed_references()
    return {
        "expired": expired,
        "purged": purged,
        "references_expired": references_expired,
        "references_purged": references_purged,
    }

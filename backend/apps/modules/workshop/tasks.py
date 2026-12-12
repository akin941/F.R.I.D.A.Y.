"""Workshop worker tasks (Phase 7 brief D10). Branch 1: the daily
retention. Branch 2a adds the call runner and the lost-call sweep.

Task names are the pack label (`workshop.tasks.*`), the names the
composition root's beat entries use (`config/celery.py`)."""

from celery import shared_task

from apps.modules.workshop import services


@shared_task(name="workshop.tasks.retention")
def retention():
    """Beat (daily, 04:45 local): unsaved builds past
    WORKSHOP_UNSAVED_RETENTION_DAYS move to the trash (never deleted here);
    trashed builds past TRASH_RETENTION_DAYS are purged with their versions
    and calls. No model call; ModelUsage rows are never deleted."""
    expired = services.expire_unsaved_builds()
    purged = services.purge_expired_trashed_builds()
    return {"expired": expired, "purged": purged}

"""Phase 22 D2: the two retention beats. No model call, no card. They run
whatever ATTACHMENTS_ENABLED says, so a store that was turned off empties."""

from celery import shared_task

from attachments import services


@shared_task(name="attachments.tasks.expire_attachments")
def expire_attachments():
    """Hourly: unused and old attachments move to the trash."""
    return services.expire_attachments()


@shared_task(name="attachments.tasks.purge_expired_trashed_attachments")
def purge_expired_trashed_attachments():
    """Daily: attachments past TRASH_RETENTION_DAYS in the trash are deleted."""
    return services.purge_expired_trashed_attachments()

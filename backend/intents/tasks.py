"""The `intents` beat (Phase 18 D6): `expire` (hourly) -- active intents
past `expires_at` become `expired` (no notice), and trashed intents older
than `TRASH_RETENTION_DAYS` are purged (ADR-009). A fixed system task: no
model call, no notice, never creates an intent."""

from celery import shared_task

from intents.services import expire_intents, purge_expired_trashed_intents


@shared_task(name="intents.tasks.expire")
def expire():
    expired = expire_intents()
    purged = purge_expired_trashed_intents()
    return {"expired": expired, "purged": purged}

"""Channel tasks (Phase 16 D1, N3). Autodiscovered by
`config.celery.app.autodiscover_tasks()`.

The broker only ever carries an `InboundMessage` id -- never message text,
an external id or a secret.
"""

import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from channels import pairing, pipeline, trail
from channels.models import InboundMessage, PairingRequest

logger = logging.getLogger(__name__)

# N3: a row still `pending` this long after it arrived was never enqueued
# (or its worker died) and is enqueued again.
REENQUEUE_AFTER = timedelta(minutes=5)
# A claim older than this is a crashed worker's.
CLAIM_STALE_AFTER = timedelta(minutes=10)
INBOUND_RETENTION = timedelta(days=7)


def _claim(inbound_id, now):
    """Atomically claim a pending row (unclaimed, or claimed by a worker
    that died). Returns the row or None."""
    stale = now - CLAIM_STALE_AFTER
    claimed = InboundMessage.objects.filter(
        Q(claimed_at__isnull=True) | Q(claimed_at__lt=stale),
        pk=inbound_id,
        outcome=InboundMessage.Outcome.PENDING,
    ).update(claimed_at=now)
    if not claimed:
        return None
    return (
        InboundMessage.objects.select_related("account", "account__workspace")
        .filter(pk=inbound_id)
        .first()
    )


@shared_task
def process_inbound(inbound_id):
    now = timezone.now()
    row = _claim(inbound_id, now)
    if row is None:
        return None
    peer = None
    try:
        outcome, peer = pipeline.process(row)
    except Exception as exc:
        # The row is closed as failed (never retried into a second reply);
        # the exception class only -- no traceback, whose frames and
        # message could carry the text.
        logger.error("channel turn failed: kind=%s error=%s", row.account.kind, type(exc).__name__)
        outcome = InboundMessage.Outcome.FAILED
    if outcome != InboundMessage.Outcome.ANSWERED:
        trail.record(
            "channel.turn",
            account=row.account,
            actor=peer.user if peer is not None else None,
            resource=peer,
            peer=trail.peer_hash(row.account, row.external_id),
            text_length=len(row.text or ""),
            reply_length=0,
            outcome=outcome,
        )
    InboundMessage.objects.filter(pk=row.pk).update(
        outcome=outcome, text="", subject="", processed_at=timezone.now()
    )
    return outcome


@shared_task
def sweep_inbound():
    """N3 + D1: re-enqueue rows still pending after `REENQUEUE_AFTER`
    (unclaimed, or claimed by a dead worker); delete rows older than
    `INBOUND_RETENTION`."""
    now = timezone.now()
    requeued = 0
    stuck = InboundMessage.objects.filter(
        Q(claimed_at__isnull=True) | Q(claimed_at__lt=now - CLAIM_STALE_AFTER),
        outcome=InboundMessage.Outcome.PENDING,
        received_at__lt=now - REENQUEUE_AFTER,
    ).values_list("pk", flat=True)
    for inbound_id in list(stuck[:500]):
        process_inbound.delay(str(inbound_id))
        requeued += 1
    deleted, _ = InboundMessage.objects.filter(received_at__lt=now - INBOUND_RETENTION).delete()
    return {"requeued": requeued, "deleted": deleted}


@shared_task
def sweep_pairing_requests():
    """Expire pending pairing requests past their hour (audited)."""
    return pairing.expire_stale(PairingRequest.objects.all())


@shared_task
def run_channel_send(send_id):
    """D7: send one approved `channel_send` card, at most once. The broker
    carries only the `ChannelSend` id."""
    from channels import send

    return send.run(send_id)


@shared_task
def sweep_channel_sends():
    """D7: re-publish sends whose dispatch was lost; a send whose worker
    was lost ends `unknown_outcome` (never re-sent)."""
    from channels import send

    redispatched, lost = send.recover_sends()
    return {"redispatched": redispatched, "lost": lost}

"""The adapters' one entry point (Phase 16 D1, N3).

`accept_envelope` inserts the `InboundMessage` dedupe row (`pending`) and
enqueues `channels.tasks.process_inbound` in `transaction.on_commit` -- an
adapter never runs the LLM inline. It returns only after its own
transaction committed (or inside the caller's, whose commit fires the
enqueue), so an adapter advances its poll cursor after this call returns
and nothing is lost: a crash between commit and enqueue leaves the row
`pending`, and `sweep_inbound` re-enqueues it.
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from channels.models import InboundMessage
from channels.trail import clean_display
from core.channels import CHANNEL_EMAIL

MESSAGE_ID_MAX_CHARS = 255
EXTERNAL_ID_MAX_CHARS = 320
# A chat message longer than this is cut before it is stored (a turn is a
# chat line, not a document).
INBOUND_TEXT_MAX_CHARS = 4000
SUBJECT_MAX_CHARS = 255


class EnvelopeRefused(ValueError):
    """The adapter handed over something that is not a usable envelope (a
    programming error in the adapter). The message is a closed phrase."""


def _clean_external_id(account, external_id):
    value = (external_id or "").strip() if isinstance(external_id, str) else ""
    if account.kind == CHANNEL_EMAIL:
        value = value.lower()
    if not value or len(value) > EXTERNAL_ID_MAX_CHARS:
        raise EnvelopeRefused("invalid external id")
    return value


def accept_envelope(account, envelope):
    """Store and enqueue one inbound message. Returns the new
    `InboundMessage`, or None for a duplicate `(account, message_id)`."""
    message_id = envelope.message_id if isinstance(envelope.message_id, str) else ""
    if not message_id or len(message_id) > MESSAGE_ID_MAX_CHARS:
        raise EnvelopeRefused("invalid message id")
    external_id = _clean_external_id(account, envelope.external_id)
    text = envelope.text if isinstance(envelope.text, str) else ""
    subject = envelope.subject if isinstance(envelope.subject, str) else ""

    with transaction.atomic():
        try:
            with transaction.atomic():
                row = InboundMessage.objects.create(
                    workspace_id=account.workspace_id,
                    account=account,
                    message_id=message_id,
                    external_id=external_id,
                    display=clean_display(envelope.display),
                    text=text[:INBOUND_TEXT_MAX_CHARS],
                    subject=subject[:SUBJECT_MAX_CHARS],
                    is_direct=bool(envelope.is_direct),
                    received_at=timezone.now(),
                )
        except IntegrityError:
            return None  # a redelivered message: already stored once
        transaction.on_commit(lambda: _enqueue(row.pk))
    return row


def _enqueue(inbound_id):
    from channels.tasks import process_inbound

    process_inbound.delay(str(inbound_id))

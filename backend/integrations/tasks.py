"""Telegram on the `channels` pipeline (MVP 9 §4/§5, Phase 16 D3).

Telegram turns no longer run here: every inbound message -- long-polled by
`manage.py run_channels` (the default `TELEGRAM_MODE=poll`) or, in webhook
mode only, delivered to `TelegramWebhookView` -- becomes a
`channels.envelope.Envelope` and goes through `channels.ingest` and
`channels.pipeline` (dedupe, private chats only, pairing, revalidation,
rate limits, the low-trust turn, the chunked reply).

What stays here is what `integrations` owns:

- the web-minted `/link <code>` (`TelegramLinkCode`), registered as a
  `channels` chat command (`handle_link`, see `IntegrationsConfig.ready`).
  A valid code pairs the sending chat as a `ChannelPeer` through
  `channels.services.pair_linked_peer` -- D2's second pairing path.
  Import direction: `integrations -> channels` (never the reverse,
  import-linter), because the link code is minted by integrations' web
  views and `channels` must not know about it;
- `process_telegram_update`, the webhook-mode entry (routes an update to its
  channel account and stores it like a poll would);
- the link-code expiry sweep.
"""

import logging

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from assistant.services import create_conversation
from channels import trail
from channels.adapters.telegram import normalize_update
from channels.ingest import EnvelopeRefused, accept_envelope
from channels.kinds import PAIRING_REPLY
from channels.models import ChannelAccount, ChannelPeer
from channels.services import pair_linked_peer
from core.channels import CHANNEL_TELEGRAM
from integrations.models import TelegramLinkCode
from workspaces.models import Workspace

logger = logging.getLogger(__name__)

LINK_COMMAND = "/link"
LINKED_REPLY = "Linked! You can now chat with Friday here."
INVALID_CODE_REPLY = "Invalid or expired code."


def _live_code(code, *, workspace_id=None):
    if not code:
        return TelegramLinkCode.objects.none()
    codes = TelegramLinkCode.objects.filter(
        code=code, consumed_at__isnull=True, expires_at__gt=timezone.now()
    )
    if workspace_id is not None:
        codes = codes.filter(workspace_id=workspace_id)
    return codes


def _still_eligible(user, workspace_id):
    """The same revalidation every relayed message gets, at claim time: a
    code minted before its user was deactivated or removed from the
    workspace is not consumable just because it has not expired (MVP 9,
    Codex review branch 3 round 3). Channels are personal-only (D1)."""
    return (
        user.is_active
        and Workspace.objects.filter(
            pk=workspace_id, type=Workspace.Type.PERSONAL, members__user=user
        ).exists()
    )


@transaction.atomic
def _consume_link_code(code, account, external_id, display):
    """Atomically claims an unexpired, unconsumed code minted for this
    account's workspace and pairs the chat. A second delivery of the same
    code (redelivery, a retried poll) fails to claim the consumed row and
    returns None -- never a double link."""
    link_code = (
        _live_code(code, workspace_id=account.workspace_id)
        .select_for_update()
        .select_related("user")
        .first()
    )
    if link_code is None or not _still_eligible(link_code.user, account.workspace_id):
        return None
    link_code.consumed_at = timezone.now()
    link_code.save(update_fields=["consumed_at", "updated_at"])
    # The audited creation path (assistant.conversation.created), private
    # when the account's turns are empty-context (D1).
    conversation = create_conversation(
        workspace=account.workspace,
        actor=link_code.user,
        title=f"{account.get_kind_display()}: {trail.clean_display(display) or 'chat'}",
        private=not account.personal,
        channel=account.kind,
    )
    return pair_linked_peer(
        account=account,
        external_id=external_id,
        user=link_code.user,
        conversation=conversation,
        display=display,
    )


def handle_link(account, *, external_id, display, argument):
    """The `/link <code>` chat command (registered with `channels.commands`).
    Returns `(succeeded, reply)`; the pipeline decides whether a failure is
    answered at all."""
    peer = _consume_link_code(argument, account, external_id, display)
    if peer is not None:
        return True, LINKED_REPLY
    return False, INVALID_CODE_REPLY


# --- webhook mode (TELEGRAM_MODE=webhook, a future VPS only) ---


def _link_argument(text):
    head, _, rest = (text or "").strip().partition(" ")
    return rest.strip() if head == LINK_COMMAND else None


def _account_for_link(code):
    """A valid link code names its workspace; webhook mode creates that
    workspace's Telegram account on first use (minting a code on the web is
    the owner turning Telegram on, as in MVP 9). Personal workspaces only."""
    link_code = _live_code(code).select_related("workspace", "user").first()
    if link_code is None or not _still_eligible(link_code.user, link_code.workspace_id):
        return None
    account, created = ChannelAccount.objects.get_or_create(
        workspace=link_code.workspace,
        kind=CHANNEL_TELEGRAM,
        defaults={"enabled": True, "personal": True, "pairing_mode": PAIRING_REPLY},
    )
    if created:
        trail.record(
            "channel.account.created",
            account=account,
            actor=link_code.user,
            enabled=True,
            personal=True,
            pairing_mode=PAIRING_REPLY,
            via="telegram_link",
        )
    return account


def webhook_account(envelope):
    """The channel account a webhook update belongs to: the account that
    paired this chat; else, for `/link <code>`, the code's workspace's
    account; else the only enabled Telegram account (pairing). None when
    nothing fits (the update is dropped)."""
    peer = (
        ChannelPeer.objects.filter(
            account__kind=CHANNEL_TELEGRAM,
            account__enabled=True,
            external_id=envelope.external_id,
            revoked_at__isnull=True,
        )
        .select_related("account", "account__workspace")
        .order_by("-paired_at")
        .first()
    )
    if peer is not None:
        return peer.account
    code = _link_argument(envelope.text)
    if code is not None:
        account = _account_for_link(code)
        if account is not None:
            return account
    enabled = list(
        ChannelAccount.objects.filter(kind=CHANNEL_TELEGRAM, enabled=True).select_related(
            "workspace"
        )[:2]
    )
    return enabled[0] if len(enabled) == 1 else None


@shared_task
def process_telegram_update(update):
    """Webhook mode: `update` is the raw, JSON-decoded Telegram Update the
    verified webhook view enqueued. Private-chat text only (anything else is
    dropped before it is stored); the message then takes the same path a
    polled one does."""
    envelope = normalize_update(update)
    if envelope is None:
        return None
    account = webhook_account(envelope)
    if account is None:
        logger.info("telegram webhook update dropped: no channel account")
        return None
    try:
        row = accept_envelope(account, envelope)
    except EnvelopeRefused:
        logger.warning("telegram webhook update refused")
        return None
    return str(row.pk) if row is not None else None


@shared_task
def sweep_expired_link_codes():
    """Periodic scan (Celery beat, embedded via the worker's `-B` flag).
    Hard-delete is fine here -- a TelegramLinkCode carries no audit value
    once expired and unconsumed, unlike an ApprovalRequest or
    PersonalAccessToken. Also runnable manually via
    `manage.py sweep_telegram_link_codes` (calls this directly, not
    `.delay()` -- no broker/worker required)."""
    deleted, _ = TelegramLinkCode.objects.filter(
        consumed_at__isnull=True, expires_at__lt=timezone.now()
    ).delete()
    return deleted

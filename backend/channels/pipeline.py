"""The one inbound pipeline (Phase 16 D1/D2, ADR-020 Proposed).

`process(row)` runs one stored `InboundMessage` (claimed by
`channels.tasks.process_inbound`) and returns its outcome:

1. a disabled account, a non-direct message or an empty text: silence;
2. a registered chat command (Telegram `/link <code>`, `channels.commands`)
   runs instead of a turn -- before pairing, so a web-minted link code pairs
   an unknown sender (strangers still spend their own budget first);
3. an unknown sender: pairing (D2) -- a chat kind gets a request (and, in
   `reply` mode, one notice with its code), email gets silence;
4. a revoked peer: silence;
5. the paired user must still be active and a member of the personal
   workspace, else silence;
6. per-peer (the `chat` throttle) and per-account
   (`CHANNEL_INBOUND_PER_HOUR`) rate limits;
7. the same `classify_intent -> build_gateway_stream -> persist` path the
   web chat and the Telegram relay run, with `channel = account.kind` (a
   low-trust constant: no connector read, no card -- tool/task drafts come
   back as "do it from the web" text). A non-personal account's turn is an
   empty-context turn (`context_scope="none"`) in a private conversation,
   so no memory extraction runs on it either (N1);
8. the reply goes to that peer's immutable id only (ADR-020's amendment
   to ADR-004: a reply to the peer's own turn is not a gated send).

Email (D6) differs in four places: no chat command is ever matched; an
unknown sender is only ever an owner-started pairing (`email_pairing`),
else silence; the turn's user text is the fixed `EMAIL_TURN_STUB` with the
subject and body excerpt in a fenced untrusted-data block, classified as
chat only (no router call, so no tool or task intent); and replies -- turn
replies only, no notices -- carry `In-Reply-To` and a `Re:` subject, at
most `EMAIL_REPLIES_PER_PEER_PER_DAY` per peer (a suppressed one is audited
as `channel.reply` with outcome `daily_cap`).

Audited as `channel.turn` and `channel.reply` with the kind, a peer hash,
lengths and outcomes; nothing here logs or audits message text, secrets or
raw external ids.
"""

import logging
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from assistant.context import (
    CONTEXT_SCOPE_FULL,
    CONTEXT_SCOPE_NONE,
    render_inbound_message_block,
)
from assistant.learn import REPLY_WEB_ONLY as LEARN_REPLY_WEB_ONLY
from assistant.learn import split_learn_prefix
from assistant.models import Conversation, Message
from assistant.services import (
    CONVERSATION_LOCAL_ONLY,
    CONVERSATION_LOCAL_ONLY_REPLY,
    build_gateway_stream,
    classify_intent,
    iter_assistant_reply_events,
    mark_conversation_private,
)
from audit.models import AuditLog
from channels import commands, email_pairing, pairing, trail
from channels.adapters import SendFailed, get_adapter
from channels.models import ChannelAccount, ChannelPeer, InboundMessage
from core.channels import CHANNEL_EMAIL
from workspaces.models import Workspace

logger = logging.getLogger(__name__)

Outcome = InboundMessage.Outcome

RATE_LIMITED_NOTICE = "You're sending messages too fast -- please wait a moment and try again."
# D6: an email turn's user text. Nothing of the mail itself ever speaks as
# the user; its subject and body go into the fenced untrusted block.
EMAIL_TURN_STUB = "An email arrived; read it and reply."
EMAIL_REPLIES_PER_PEER_PER_DAY = 20


def _parse_rate(rate):
    """`"<count>/<period>"`, period s/m/h/d -- DRF's own format."""
    num, period = rate.split("/")
    return int(num), {"s": 1, "m": 60, "h": 3600, "d": 86400}[period[0]]


def _over_limit(key, limit, window):
    cache.add(key, 0, timeout=window)
    return cache.incr(key) > limit


def peer_rate_limited(peer):
    """The web chat's `chat` throttle budget, per peer (mirrors the
    Telegram relay's limiter)."""
    limit, window = _parse_rate(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["chat"])
    return _over_limit(f"channel-peer-throttle:{peer.pk}", limit, window)


def account_rate_limited(account):
    return _over_limit(
        f"channel-account-throttle:{account.pk}", settings.CHANNEL_INBOUND_PER_HOUR, 3600
    )


def stranger_rate_limited(account):
    """Unknown senders have their own per-account budget
    (`CHANNEL_STRANGER_PER_HOUR`), so a stranger flood never spends the
    paired peers' `CHANNEL_INBOUND_PER_HOUR`."""
    return _over_limit(
        f"channel-stranger-throttle:{account.pk}", settings.CHANNEL_STRANGER_PER_HOUR, 3600
    )


def pairing_notices_limited(account):
    """Pairing notices per account per hour (review fix 1): strangers
    cannot make Friday spam codes. Beyond the cap the request is still
    recorded for the owner, but nothing is sent."""
    return _over_limit(
        f"channel-pairing-notices:{account.pk}", settings.CHANNEL_PAIRING_NOTICES_PER_HOUR, 3600
    )


def email_reply_cap_reached(account, external_id):
    """D6: replies actually sent to this peer in the last 24 hours, counted
    from the `channel.reply` audit rows (durable across restarts)."""
    return (
        AuditLog.objects.filter(
            action="channel.reply",
            workspace_id=account.workspace_id,
            created_at__gte=timezone.now() - timedelta(days=1),
            metadata__kind=CHANNEL_EMAIL,
            metadata__peer=trail.peer_hash(account, external_id),
            metadata__outcome="sent",
        ).count()
        >= EMAIL_REPLIES_PER_PEER_PER_DAY
    )


def _send(account, external_id, text, *, kind_of_send, reply_context=None):
    """Deliver `text` to `external_id` through the kind's adapter and audit
    it (`channel.reply`: kind, peer hash, length, outcome). `reply_context`
    (email: the inbound Message-ID and subject) goes to an adapter that
    offers `send_reply`.

    Email (review fix 8): the daily-cap check, the send and its audit row
    run under a row lock on the peer, so two workers replying to the same
    peer at once cannot both pass a cap that only one of them fits under."""
    if account.kind != CHANNEL_EMAIL:
        return _deliver(account, external_id, text, kind_of_send, reply_context)
    # The peer row lock is held across the SMTP I/O on purpose: it is one
    # peer's row, for at most the adapter's I/O timeout (<=30 s), and only
    # holding it through the send keeps the cap check and the `sent` audit
    # row atomic.
    with transaction.atomic():
        ChannelPeer.objects.select_for_update().filter(
            account=account, external_id=external_id
        ).first()
        return _deliver(account, external_id, text, kind_of_send, reply_context)


def _deliver(account, external_id, text, kind_of_send, reply_context):
    adapter = get_adapter(account.kind)
    if adapter is None:
        outcome = "no_adapter"
    elif account.kind == CHANNEL_EMAIL and email_reply_cap_reached(account, external_id):
        outcome = "daily_cap"
    else:
        try:
            if reply_context is not None and hasattr(adapter, "send_reply"):
                adapter.send_reply(account, external_id, text, **reply_context)
            else:
                adapter.send(account, external_id, text)
            outcome = "sent"
        except SendFailed as exc:
            outcome = exc.code if isinstance(exc.code, str) else "failed"
    trail.record(
        "channel.reply",
        account=account,
        peer=trail.peer_hash(account, external_id),
        length=len(text),
        outcome=outcome[:40],
        reply=kind_of_send,
    )
    if outcome != "sent":
        logger.warning("channel reply not delivered: kind=%s outcome=%s", account.kind, outcome)
    return outcome


def _still_eligible(peer):
    user = peer.user
    return (
        user.is_active
        and peer.workspace.type == Workspace.Type.PERSONAL
        and Workspace.objects.filter(pk=peer.workspace_id, members__user=user).exists()
    )


def process(row):
    """Run one claimed inbound row; returns `(outcome, peer)`."""
    account = row.account
    if not account.enabled:
        return Outcome.DISABLED, None
    if not row.is_direct:
        return Outcome.NOT_DIRECT, None
    is_email = account.kind == CHANNEL_EMAIL
    text = (row.text or "").strip()
    if not text and not (is_email and (row.subject or "").strip()):
        return Outcome.EMPTY, None

    peer = (
        ChannelPeer.objects.filter(account=account, external_id=row.external_id)
        .select_related("user", "workspace", "conversation")
        .first()
    )
    # Strangers spend their own budget, never the paired peers'.
    if peer is None and stranger_rate_limited(account):
        return Outcome.RATE_LIMITED, None
    # Mail text is never a command (D6): it is untrusted data only.
    command = None if is_email else commands.match(account.kind, text)
    if command is not None:
        # Before pairing: a web-minted `/link` code pairs an unknown sender
        # (D2's second path) or re-links a revoked one. A known peer spends
        # its own `chat` budget on commands too.
        if peer is not None and peer_rate_limited(peer):
            return Outcome.RATE_LIMITED, peer
        _run_command(account, row, peer, *command)
        return Outcome.COMMAND, peer
    if peer is None:
        if is_email:
            return email_pairing.pair_by_mail(account, row), None
        return _unknown_sender(account, row), None
    if peer.revoked_at is not None:
        return Outcome.REVOKED, peer
    if not _still_eligible(peer):
        return Outcome.INELIGIBLE, peer
    if account_rate_limited(account):
        return Outcome.RATE_LIMITED, peer
    if peer_rate_limited(peer):
        if not is_email:  # D6: no mail but turn replies
            _send(account, peer.external_id, RATE_LIMITED_NOTICE, kind_of_send="notice")
        return Outcome.RATE_LIMITED, peer

    _run_turn(account, peer, row)
    return Outcome.ANSWERED, peer


def _may_answer_failure(account, peer):
    """A failed command is answered only where an ordinary message would
    get an answer or a pairing notice: never on a `silent` account, never
    to a revoked or ineligible peer."""
    if account.pairing_mode == pairing.PAIRING_SILENT:
        return False
    if peer is None:
        return True
    return peer.revoked_at is None and _still_eligible(peer)


def _run_command(account, row, peer, handler, argument):
    # Decided before the handler runs: a successful /link re-pairs the peer.
    may_answer_failure = _may_answer_failure(account, peer)
    succeeded, reply = handler(
        account, external_id=row.external_id, display=row.display, argument=argument
    )
    if reply and (succeeded or may_answer_failure):
        _send(account, row.external_id, reply, kind_of_send="command")


def _unknown_sender(account, row):
    with transaction.atomic():
        locked = ChannelAccount.objects.select_for_update().get(pk=account.pk)
        code = pairing.request_pairing(locked, external_id=row.external_id, display=row.display)
    if code is None:
        return Outcome.PAIRING if account.kind in pairing.CHAT_KINDS else Outcome.UNKNOWN_SENDER
    if pairing_notices_limited(account):
        trail.record(
            "channel.pairing.notice_suppressed",
            account=account,
            peer=trail.peer_hash(account, row.external_id),
        )
        return Outcome.PAIRING
    _send(
        account,
        row.external_id,
        pairing.PAIRING_NOTICE.format(code=code),
        kind_of_send="pairing",
    )
    return Outcome.PAIRING


def _email_turn(row):
    """D6: `(content, classification, inbound_block, reply_context)` for an
    email turn -- a fixed stub as the user text, chat only (the router never
    sees the mail), the subject and body excerpt fenced as untrusted data."""
    block = render_inbound_message_block(
        source=CHANNEL_EMAIL, subject=row.subject or "", body=row.text or ""
    )
    reply_context = {
        # The dedupe key is the Message-ID when the mail had a valid one.
        "in_reply_to": row.message_id if row.message_id.startswith("<") else "",
        "subject": row.subject or "",
    }
    classification = {"intent": Message.Intent.CHAT, "intent_payload": {}}
    return EMAIL_TURN_STUB, classification, block, reply_context


def _run_turn(account, peer, row):
    text = (row.text or "").strip()
    conversation = peer.conversation
    user = peer.user
    kind = account.kind
    if account.personal:
        scope = CONTEXT_SCOPE_FULL
    else:
        scope = CONTEXT_SCOPE_NONE
        # N1: no memory extraction on a non-personal channel conversation,
        # even one created while the account was still personal.
        if not Conversation.objects.filter(pk=conversation.pk, private=True).exists():
            mark_conversation_private(conversation=conversation, actor=user)
            conversation.refresh_from_db()

    if kind != CHANNEL_EMAIL and split_learn_prefix(text)[0]:
        # Phase 18 D4: `/öğren` is a web-only command -- answered with a
        # Friday template; nothing is read and no model is called.
        _send(account, peer.external_id, LEARN_REPLY_WEB_ONLY, kind_of_send="notice")
        return
    if kind == CHANNEL_EMAIL:
        content, classification, inbound_block, reply_context = _email_turn(row)
    else:
        content, inbound_block, reply_context = text, "", None
        classification = classify_intent(
            conversation, actor=user, content=text, client_local_date=None, channel=kind
        )
    gateway_stream, usage_holder, memory_ids, chunk_ids, _overlay = build_gateway_stream(
        conversation,
        actor=user,
        content=content,
        channel=kind,
        intent=classification["intent"],
        context_scope=scope,
        inbound_block=inbound_block,
    )
    Message.objects.create(
        workspace=conversation.workspace,
        conversation=conversation,
        role=Message.Role.USER,
        content=content,
        status=Message.Status.COMPLETE,
        created_by=user,
        intent=classification["intent"],
        intent_payload=classification["intent_payload"],
        channel=kind,
    )
    reply_text, error_type = _consume(
        conversation, gateway_stream, usage_holder, memory_ids, chunk_ids, kind
    )
    note = draft_description(classification)
    if note:
        reply_text = f"{reply_text}\n\n{note}" if reply_text else note
    trail.record(
        "channel.turn",
        account=account,
        actor=user,
        resource=peer,
        peer=trail.peer_hash(account, peer.external_id),
        text_length=len(text),
        reply_length=len(reply_text),
        intent=classification["intent"],
        context_scope=scope,
        outcome="error" if error_type else "answered",
    )
    if reply_text:
        _send(
            account,
            peer.external_id,
            reply_text,
            kind_of_send="turn",
            reply_context=reply_context,
        )


def _consume(conversation, gateway_stream, usage_holder, memory_ids, chunk_ids, kind):
    """The reply's structured events, consumed server-side through the same
    single write site the web chat and the Telegram relay use."""
    chunks = []
    error_type = None
    for event in iter_assistant_reply_events(
        conversation,
        gateway_stream,
        usage_holder,
        request_id=str(uuid.uuid4()),
        memory_ids=memory_ids,
        chunk_ids=chunk_ids,
        channel=kind,
    ):
        if event["type"] == "chunk":
            chunks.append(event["text"])
        elif event["type"] == "error":
            error_type = event["error_type"]
    if error_type == CONVERSATION_LOCAL_ONLY:
        return CONVERSATION_LOCAL_ONLY_REPLY, error_type
    if error_type is not None:
        return f"(Something went wrong: {error_type}.)", error_type
    return "".join(chunks), None


def draft_description(classification):
    """A task or tool draft from a channel turn is text only: a channel
    never creates or decides a card (D1, ADR-020). Acting on it means
    sending the same request from the web chat."""
    intent = classification["intent"]
    payload = classification["intent_payload"]
    if intent == Message.Intent.TASK_DRAFT:
        due = f" (due {payload['due_date']})" if payload.get("due_date") else ""
        return (
            f'(I would create a task "{payload["title"]}"{due} -- send this from the '
            "web chat if you'd like me to actually do it.)"
        )
    if intent == Message.Intent.TOOL_REQUEST:
        return (
            f'(I would run the "{payload["tool_name"]}" tool -- send this from the '
            "web chat if you'd like me to actually do it.)"
        )
    return None

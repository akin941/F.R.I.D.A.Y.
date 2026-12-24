"""A chat turn with attachments (Phase 22 branch 2; brief D3-D6, ADR-028
decisions 3-6). It only reads and answers: no router, voice or home route, no
skill, connector, draft card or follow-up.

`start_turn()` checks everything before it changes anything (a refusal is an
`AttachmentServiceError` and leaves no message, mark or usage row), stores the
owner's message with its attachment links in one transaction, and returns the
reply stream:

- at least one picture: one `chat.vision` call, not streamed;
- documents only: one streamed `chat.document` call.

Without cloud consent for every attachment the call is local-only and
personal, and the conversation becomes personal, private and local-only for
good in the transaction that stores the message: the answer may repeat the
file, and later turns carry the answer (ADR-028 amendment, Phase 23). In such a
conversation a later attachment is answered locally too, whatever its consent.
An attachment is sent once: later turns see a marker line
(`assistant.context`).

The gateway call runs in a helper thread (`_relay`), so the reply stream can
send `status` events while a local model is busy for minutes.
"""

import contextvars
import logging
import queue
import threading
from collections import Counter
from dataclasses import dataclass

from django.conf import settings
from django.db import connections, transaction

from ai_core import vision
from ai_core.exceptions import GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from assistant.context import build_context, conversation_limits, render_attachment_block
from assistant.learn import split_learn_prefix
from assistant.models import Message, MessageAttachment
from assistant.services import (
    CONVERSATION_LOCAL_ONLY,
    MODEL_WAITING,
    conversation_has_personal_data,
    mark_conversation_local_only,
    split_skill_prefix,
)
from attachments import services as store
from attachments.models import Attachment
from audit.services import record_audit
from core.channels import CHANNEL_WEB
from memory.services import conversation_memory_counts

logger = logging.getLogger(__name__)

# Literals, so the purpose-coverage scan sees them; a test keeps them equal to
# the names `attachments.services` probes with.
VISION_PURPOSE = "chat.vision"
DOCUMENT_PURPOSE = "chat.document"

# A `status` event at the start and after every this many seconds of silence.
STATUS_INTERVAL_SECONDS = 15
# Streamed pieces waiting for a slow browser; then the helper waits, looking
# every PUT_POLL_SECONDS whether the browser has left.
QUEUE_SIZE = 32
PUT_POLL_SECONDS = 0.5
THREAD_NAME = "friday-attachment-turn"


class AttachmentNotSupportedHere(store.AttachmentServiceError):
    """Attachments work only in a typed message in the web chat."""

    code = "attachment_not_supported_here"


class AttachmentTooMany(store.AttachmentServiceError):
    """Too many attachments in one message."""

    code = "attachment_too_many"


class AttachmentModelUnavailable(store.AttachmentServiceError):
    """No model may answer this message."""

    code = "no_provider"
    status = 409

    def __init__(self, extra):
        super().__init__()
        self.extra = extra


class AttachmentVisionRequired(AttachmentModelUnavailable):
    """No allowed model reads pictures."""

    code = "attachment_vision_required"


class AttachmentLocalModelRequired(AttachmentModelUnavailable):
    """No local model may answer, and the cloud is not allowed."""

    code = "attachment_local_model_required"


class AttachmentPersonalModelRequired(AttachmentModelUnavailable):
    """No model is allowed for personal data."""

    code = "attachment_personal_model_required"


class AttachmentModelCooling(AttachmentModelUnavailable):
    """Every allowed model is pausing after errors."""

    code = "attachment_model_cooling"


class ConversationLocalOnly(AttachmentModelUnavailable):
    """This conversation holds a file kept from the cloud; no local model."""

    code = CONVERSATION_LOCAL_ONLY


# The gateway's `routing_reason` -> error (brief D6); any other reason is the
# plain `no_provider`.
MODEL_ERRORS = {
    "vision_required": AttachmentVisionRequired,
    "local_only_required": AttachmentLocalModelRequired,
    "personal_data_required": AttachmentPersonalModelRequired,
    "all_cooling": AttachmentModelCooling,
}


class AttachmentPrivateAckRequired(store.AttachmentServiceError):
    """This message makes the conversation private for good."""

    code = "attachment_private_ack_required"
    status = 409

    def __init__(self, extra):
        super().__init__()
        self.extra = extra


@dataclass
class AttachmentTurn:
    message: Message
    gateway_stream: object
    usage_holder: dict
    memory_ids: list
    chunk_ids: list
    overlay_source_workspaces: dict
    # A document was cut, when it was stored or for this turn.
    truncated: bool


def start_turn(
    conversation,
    *,
    actor,
    channel,
    input_mode,
    content,
    references,
    acknowledge_private=False,
    report_extra=None,
):
    """Check, store and start one attachment turn. `references` are the
    body's `{"id", "cloud_allowed"}` entries, in order."""
    if channel != CHANNEL_WEB:
        raise AttachmentNotSupportedHere()
    store.require_access(actor=actor, workspace=conversation.workspace, channel=channel)
    if (
        input_mode != Message.InputMode.TEXT
        or split_learn_prefix(content)[0]
        or split_skill_prefix(content)[0] is not None
    ):
        raise AttachmentNotSupportedHere()

    if len(references) > int(settings.ATTACHMENT_MAX_PER_TURN):
        raise AttachmentTooMany()
    rows = store.get_live(
        actor=actor,
        workspace=conversation.workspace,
        ids=[reference["id"] for reference in references],
    )
    consents = [bool(reference["cloud_allowed"]) for reference in references]
    image_rows = [row for row in rows if row.kind == Attachment.Kind.IMAGE]
    if len(image_rows) > vision.max_images():
        raise AttachmentTooMany()
    already_local = conversation_limits(conversation)["local_only"]
    local_only = already_local or not all(consents)
    _require_model(conversation, images=bool(image_rows), local_only=local_only)
    # Also in a personal conversation: "only this Mac's models" is a new limit.
    if local_only and not already_local and not acknowledge_private:
        raise AttachmentPrivateAckRequired(_privacy_effects(conversation))

    # The content is read before anything is stored, so a purge between here
    # and the model call cannot leave a message without its attachment.
    pictures = [_picture(row) for row in image_rows]
    documents = [(row.text, row.truncated) for row in rows if row.kind == Attachment.Kind.DOCUMENT]
    message = _store_message(
        conversation,
        actor=actor,
        channel=channel,
        content=content,
        rows=rows,
        consents=consents,
        local_only=local_only,
    )
    return _answer(
        conversation,
        message,
        actor=actor,
        channel=channel,
        pictures=pictures,
        documents=documents,
        local_only=local_only,
        report_extra=report_extra,
    )


# --- before anything is stored ---------------------------------------------------


def _require_model(conversation, *, images, local_only):
    """The gateway's own selection, without a call or a usage row."""
    gateway = InferenceGateway()
    limits = conversation_limits(conversation)
    personal = limits["personal_data"]
    probe = {
        "purpose": VISION_PURPOSE if images else DOCUMENT_PURPOSE,
        "vision": images,
        "params": store.TURN_PARAMS,
    }
    gap = gateway.provider_gap(**probe, local_only=local_only, personal_data=local_only or personal)
    if gap is None:
        return
    error = MODEL_ERRORS.get(gap, AttachmentModelUnavailable)
    if limits["local_only"] and gap != "all_cooling":
        error = ConversationLocalOnly
    raise error(
        {
            # Would the same message find a model if every attachment were
            # allowed to reach the cloud? Answered for THIS conversation, so
            # the UI never offers consent where it cannot help.
            "cloud_consent_helps": local_only
            and not limits["local_only"]
            and gateway.has_eligible_provider(**probe, personal_data=personal),
            **store.model_availability(personal_data=personal),
        },
    )


def _privacy_effects(conversation):
    """What keeping this conversation local changes: counts and flags."""
    approved, pending = (0, 0) if conversation.private else conversation_memory_counts(conversation)
    # Cooldowns are ignored: they pass, the mark does not.
    later = InferenceGateway().eligible_providers(
        purpose="chat", personal_data=True, local_only=True
    )
    return {
        "already_private": conversation.private,
        "memories_to_archive": approved,
        "suggestions_to_reject": pending,
        "personal_data_effect": "limited" if later else "unavailable",
    }


def _picture(row):
    found = store.read_image(row)
    if found is None:
        raise store.AttachmentNotFound()
    return vision.attachment_from_bytes(found[0])


# --- storing -------------------------------------------------------------------------


@transaction.atomic
def _store_message(conversation, *, actor, channel, content, rows, consents, local_only):
    """The mark, the message, its links and the audit rows: all or nothing."""
    if local_only:
        mark_conversation_local_only(conversation=conversation, actor=actor)
    message = Message.objects.create(
        workspace=conversation.workspace,
        conversation=conversation,
        role=Message.Role.USER,
        content=content,
        status=Message.Status.COMPLETE,
        created_by=actor,
        intent=Message.Intent.CHAT,
        channel=channel,
        attachment_counts=Counter(row.kind for row in rows),
    )
    store.mark_attached(rows)
    MessageAttachment.objects.bulk_create(
        MessageAttachment(
            workspace=conversation.workspace,
            message=message,
            attachment=row,
            kind=row.kind,
            ordinal=ordinal,
            sha256=row.sha256,
            cloud_allowed=cloud_allowed,
        )
        for ordinal, (row, cloud_allowed) in enumerate(zip(rows, consents, strict=True), start=1)
    )
    for row, cloud_allowed in zip(rows, consents, strict=True):
        # Never the label, the text or the bytes (brief D14).
        record_audit(
            action="attachments.used_in_message",
            actor=actor,
            workspace=conversation.workspace,
            resource=row,
            metadata={
                "attachment_id": str(row.pk),
                "message_id": str(message.pk),
                "kind": row.kind,
                "content_type": row.content_type,
                "size": row.size,
                "sha256": row.sha256,
                "page_count": row.page_count,
                "char_count": row.char_count,
                # The owner's consent for this file, and what the call did:
                # one file without consent keeps the whole message local.
                "cloud_allowed": cloud_allowed,
                "local_only": local_only,
            },
        )
    return message


# --- the model call --------------------------------------------------------------------


def _answer(
    conversation, message, *, actor, channel, pictures, documents, local_only, report_extra
):
    block, block_report = render_attachment_block(documents, images=len(pictures))
    messages, context_report, prompt_version, memory_ids, chunk_ids, overlay = build_context(
        conversation,
        actor=actor,
        new_user_content=message.content,
        channel=channel,
        attachment_block=block,
        current_message_id=message.pk,
    )
    usage_holder = {}
    arguments = {
        "messages": messages,
        "actor": actor,
        "workspace": conversation.workspace,
        "prompt_version": prompt_version,
        "params": store.TURN_PARAMS,
        "context_report": {
            **context_report,
            "attachments": {**block_report, "local_only": local_only},
            **(report_extra or {}),
        },
        "on_usage": lambda usage: usage_holder.__setitem__("usage", usage),
        "personal_data": local_only or conversation_has_personal_data(conversation),
        "local_only": local_only,
        "read_timeout": max(settings.AI_TIMEOUT_READ, int(settings.ATTACHMENT_VISION_TIMEOUT_READ)),
        "retry_timeouts": False,
    }

    def pieces():
        gateway = InferenceGateway()
        if pictures:
            result = gateway.complete(purpose=VISION_PURPOSE, images=pictures, **arguments)
            yield result.text
        else:
            yield from gateway.complete(purpose=DOCUMENT_PURPOSE, stream=True, **arguments)

    return AttachmentTurn(
        message=message,
        gateway_stream=_relay(pieces),
        usage_holder=usage_holder,
        memory_ids=memory_ids,
        chunk_ids=chunk_ids,
        overlay_source_workspaces=overlay,
        truncated=block_report["truncated"],
    )


_PIECE, _END, _ERROR = "piece", "end", "error"


def _next_item(items, timeout):
    """`items.get`, or `queue.Empty` after `timeout` seconds (the seam tests
    patch to move the clock)."""
    return items.get(timeout=timeout)


def _relay(pieces):
    """Run `pieces()` in a helper thread and yield what it yields, with
    `MODEL_WAITING` at the start and after every STATUS_INTERVAL_SECONDS
    without data. The thread starts with the first `next()`, under a copy of
    that context (the request id), on database connections of its own.

    Closing this generator (the browser left) never waits for the thread: a
    document stream is closed at its next piece, a picture call runs to its
    end, and both write their usage row."""
    items = queue.Queue(maxsize=QUEUE_SIZE)
    left = threading.Event()

    def put(item):
        while not left.is_set():
            try:
                items.put(item, timeout=PUT_POLL_SECONDS)
            except queue.Full:
                continue
            return True
        return False

    def work():
        outcome = (_END, None)
        try:
            stream = pieces()
            try:
                for piece in stream:
                    if not put((_PIECE, piece)):
                        break
            finally:
                stream.close()
        except BaseException as exc:  # noqa: BLE001 -- raised again by the reader
            outcome = (_ERROR, exc)
        finally:
            connections.close_all()
        # Last, so a reader that has seen it finds the connections closed.
        if not put(outcome) and not isinstance(outcome[1], GatewayError | None):
            logger.error("attachment turn failed unread: %s", type(outcome[1]).__name__)

    context = contextvars.copy_context()
    # A daemon: a stopping server does not wait minutes for a picture. The
    # stale-attempt beat then closes the call's reservation.
    threading.Thread(target=context.run, args=(work,), name=THREAD_NAME, daemon=True).start()
    try:
        yield MODEL_WAITING
        while True:
            try:
                kind, value = _next_item(items, STATUS_INTERVAL_SECONDS)
            except queue.Empty:
                yield MODEL_WAITING
                continue
            if kind == _END:
                return
            if kind == _ERROR:
                raise _as_reply_error(value)
            yield value
    finally:
        left.set()


def _as_reply_error(exc):
    """The row the pre-check found is gone: the same code as the 409."""
    if isinstance(exc, NoProviderAvailable) and exc.routing_reason in MODEL_ERRORS:
        return GatewayError(MODEL_ERRORS[exc.routing_reason].code, retryable=exc.retryable)
    return exc


# --- the message list -----------------------------------------------------------------


def message_attachments(messages, *, actor, workspace):
    """`{message_id: [entry, ...]}` for the owner's message list. `id` is
    null after a purge; `available` is false for a purged or trashed file."""
    links = list(
        MessageAttachment.objects.for_actor(actor, workspace=workspace)
        .filter(message__in=[message.pk for message in messages])
        .order_by("ordinal")
    )
    # A separate query, not select_related: that would load the content.
    rows = {
        row.pk: row
        for row in Attachment.all_objects.for_actor(actor, workspace=workspace).filter(
            pk__in={link.attachment_id for link in links if link.attachment_id}
        )
    }
    found = {}
    for link in links:
        row = rows.get(link.attachment_id)
        found.setdefault(link.message_id, []).append(
            {
                "id": str(row.pk) if row else None,
                "kind": link.kind,
                "label": row.label if row else "",
                "width": row.width if row else None,
                "height": row.height if row else None,
                "page_count": row.page_count if row else None,
                "truncated": bool(row and row.truncated),
                "cloud_allowed": link.cloud_allowed,
                "available": bool(row and row.deleted_at is None),
            }
        )
    return found

"""`channel_send` -- the outbound gated tool (Phase 16 D7, ADR-020 decision 4).

A reply to a paired peer's own turn is not a gated send (the pipeline);
any message Friday **starts itself** on a channel is this write, decided on
`/approvals` over the web only (`approvals.services.approve_request`
refuses every other channel), and an unattended flow may only *propose* it
(ADR-019). `channels` registers it into `tools.registry` at startup
(`ChannelsConfig.ready`) the way `connectors` registers its manifest writes;
`tools` and `approvals` never import `channels`.

The card's life:

1. **Request** (`precheck_request` + `prepare_payload`, no network):
   `{"arguments": {"peer": <ChannelPeer UUID, dashed>, "text": ...}}` is
   validated by `SendArgs` (text 1..4000 characters); the peer is reached
   through `for_actor()` in the card's workspace and must be paired,
   unrevoked, still eligible, on an enabled account of a supported kind and
   under the daily cap. The stored payload is built here, wholesale: the
   normalized arguments, their sha256, the peer/account/kind snapshot and
   the decision-dialog rows (kind, peer display, the whole text).
2. **Approval** (`create_execution`, inside the decision's transaction): the
   peer is checked again; a peer revoked or an account disabled since the
   proposal ends the execution `failed` with a closed code right there --
   nothing is ever sent. Otherwise a `pending` `ChannelSend`.
3. **Execution** (`channels.tasks.run_channel_send`): claims the `pending`
   row under a lock on the peer (checks again, counts the per-peer daily
   cap, sets `started_at`), then hands exactly the snapshotted text to the
   kind's adapter once (it chunks to the provider's limit itself). Never
   retried: `SendFailed` -> `failed` with the adapter's closed code, any
   other exception -> `unknown_outcome`, a lost worker -> `unknown_outcome`
   (`recover_sends`).

Every terminal outcome is audited `channel.send` with the kind, the peer
hash, the length and the outcome -- never the text or a raw external id.
"""

import hashlib
import json
import logging
import re
import unicodedata
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from channels import trail
from channels.adapters import SendFailed, get_adapter
from channels.models import ChannelPeer, ChannelSend
from core.channels import CHANNEL_EMAIL
from core.unattended import deny_if_unattended
from tools.registry import (
    DATA_CLASS_PERSONAL,
    DraftArguments,
    ToolDecisionForbidden,
    ToolSpec,
    ToolValidationError,
    get_tool,
    register_tool,
    unregister_tool,
)
from workspaces.models import Workspace

logger = logging.getLogger(__name__)

TOOL_NAME = "channel_send"
TEXT_MAX_CHARS = 4000
# A `pending` row unclaimed this long had its dispatch lost (re-published);
# a `running` row this old had its worker lost (`unknown_outcome`).
PENDING_REDISPATCH_AFTER = timedelta(seconds=60)
RUNNING_LOST_AFTER = timedelta(minutes=10)

Status = ChannelSend.Status

# Closed codes this module sets itself.
PEER_UNAVAILABLE = "peer_unavailable"
ACCOUNT_DISABLED = "account_disabled"
UNSUPPORTED_KIND = "unsupported_kind"
NO_ADAPTER = "no_adapter"
RATE_LIMITED = "rate_limited"
SNAPSHOT_CHANGED = "snapshot_changed"
WORKER_LOST = "worker_lost"
UNKNOWN = "unknown"
SEND_FAILED = "send_failed"

# Kinds `channel_send` never delivers. Email (D6) is reply-only per
# ADR-020: its adapter answers a peer's own mail (`Auto-Submitted:
# auto-replied`, `In-Reply-To`, capped per day); a message Friday starts
# itself would need its own SMTP path, so email is refused here with a
# closed `unsupported_kind` (at request and again at execution).
UNSUPPORTED_KINDS = frozenset({CHANNEL_EMAIL})

_UUID_RE = r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
_CODE_RE = re.compile(r"\A[a-z][a-z0-9_]{0,39}\Z")

DESCRIPTION = (
    "Send a message Friday starts itself to one of the owner's paired chat contacts "
    "(Telegram, Discord, Slack, Signal). `peer` is the contact's id from the list below "
    "(the dashed UUID), `text` the exact message (at most 4000 characters). Needs the "
    "owner's approval on the web each time."
)


class SendArgs(serializers.Serializer):
    # The dashed UUID form only: a flow's scrubber redacts 32 bare hex
    # characters as a possible secret (fail closed), the dashed form survives.
    peer = serializers.RegexField(_UUID_RE)
    text = serializers.CharField(min_length=1, max_length=TEXT_MAX_CHARS)

    def validate_peer(self, value):
        return str(uuid.UUID(value))


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def arguments_sha256(arguments):
    return hashlib.sha256(canonical_json(arguments).encode("utf-8")).hexdigest()


def _clean_arguments(payload):
    arguments = (payload or {}).get("arguments")
    if not isinstance(arguments, dict):
        raise ToolValidationError("payload.arguments must be an object.")
    serializer = SendArgs(data=arguments)
    if not serializer.is_valid():
        # Field names only -- the rejected values are the caller's data.
        raise ToolValidationError(f"Invalid arguments: {', '.join(sorted(serializer.errors))}.")
    return dict(serializer.validated_data)


def _still_eligible(peer):
    user = peer.user
    return (
        user.is_active
        and peer.workspace.type == Workspace.Type.PERSONAL
        and Workspace.objects.filter(pk=peer.workspace_id, members__user=user).exists()
    )


def peer_refusal(peer):
    """Why this peer cannot be sent to now (a closed code), or None."""
    if peer is None or peer.revoked_at is not None or not _still_eligible(peer):
        return PEER_UNAVAILABLE
    if not peer.account.enabled:
        return ACCOUNT_DISABLED
    if peer.account.kind in UNSUPPORTED_KINDS:
        return UNSUPPORTED_KIND
    return None


def sends_today(peer, now=None):
    """Sends that reached (or may have reached) the adapter for this peer in
    the last 24 hours -- every row that was claimed (`started_at` set)."""
    now = now or timezone.now()
    return ChannelSend.objects.filter(peer=peer, started_at__gte=now - timedelta(days=1)).count()


def _over_daily_cap(peer):
    return sends_today(peer) >= settings.CHANNEL_SEND_PER_PEER_PER_DAY


def _visible_peer(actor, workspace, peer_id):
    return (
        ChannelPeer.objects.for_actor(actor, workspace=workspace)
        .select_related("account", "user", "workspace")
        .filter(pk=peer_id)
        .first()
    )


# --- request ---


def precheck_request(workspace, actor, payload):
    """`ToolSpec.precheck_request`: the arguments and the peer as the
    requesting actor sees it (`for_actor()` in the card's workspace).
    Returns the peer id `prepare_payload` re-checks inside the
    transaction. Only the peer's own user (the owner who paired it) may
    propose a message to it -- another member of the workspace sees it as
    unavailable."""
    arguments = _clean_arguments(payload)
    peer = _visible_peer(actor, workspace, arguments["peer"])
    if peer is not None and peer.user_id != getattr(actor, "pk", None):
        peer = None
    refusal = peer_refusal(peer)
    if refusal is not None:
        raise ToolValidationError(f"This contact cannot receive messages ({refusal}).")
    return str(peer.pk)


def display_rows(peer, text):
    """Decision-dialog rows: exactly where the message goes and what it says."""
    account = peer.account
    return [
        {"label": "Kanal", "value": account.kind},
        {"label": "Alıcı", "value": peer.display or "—"},
        {
            "label": "Hesap",
            "value": "kişisel" if account.personal else "kişisel değil (boş bağlam)",
        },
        {"label": "Mesaj", "value": text},
        {"label": "Uzunluk", "value": f"{len(text)} karakter"},
    ]


def prepare_payload(workspace, payload, *, precheck):
    """`ToolSpec.prepare_payload`: the stored snapshot, built wholesale."""
    arguments = _clean_arguments(payload)
    if arguments["peer"] != precheck:
        raise ToolValidationError("This contact cannot receive messages (peer_unavailable).")
    peer = (
        ChannelPeer.objects.select_related("account", "user", "workspace")
        .filter(pk=precheck, workspace=workspace)
        .first()
    )
    refusal = peer_refusal(peer)
    if refusal is not None:
        raise ToolValidationError(f"This contact cannot receive messages ({refusal}).")
    if _over_daily_cap(peer):
        raise ToolValidationError(f"This contact cannot receive messages ({RATE_LIMITED}).")
    return {
        "tool": TOOL_NAME,
        "arguments": arguments,
        "arguments_sha256": arguments_sha256(arguments),
        "peer_id": str(peer.pk),
        "account_id": str(peer.account_id),
        "kind": peer.account.kind,
        "display": {"rows": display_rows(peer, arguments["text"])},
    }


def describe_request(approval_request):
    """The decision dialog, from the snapshot only, in the connector-write
    shape the web already renders (rows in full + the exact JSON)."""
    payload = approval_request.payload or {}
    arguments = payload.get("arguments") or {}
    return {
        "kind": "connector_write",
        "connector": "channels",
        "connector_name": "Kanal mesajı",
        "tool": TOOL_NAME,
        "tool_description": "Friday'in kendi başlattığı bir mesaj; yalnızca onaylarsan gider.",
        "data_class": DATA_CLASS_PERSONAL,
        "manifest_version": None,
        "rows": (payload.get("display") or {}).get("rows", []),
        "context_rows": [],
        "arguments_json": canonical_json(arguments),
        "arguments_sha256": payload.get("arguments_sha256", ""),
    }


def describe_execution(approval_request):
    send = ChannelSend.objects.filter(approval_request=approval_request).first()
    if send is None:
        return None
    return {
        "status": send.status,
        "error_type": send.error_code,
        "started_at": send.started_at.isoformat() if send.started_at else None,
        "finished_at": send.finished_at.isoformat() if send.finished_at else None,
    }


# --- approval ---


def authorize_decision(approval_request, actor):
    """`ToolSpec.authorize_decision`: only the peer's own user (the owner
    who paired it) approves a message to it; an admin of the workspace is
    refused (403, the card stays pending). A peer gone since the proposal
    is left to `create_execution`, which ends the send `peer_unavailable`."""
    payload = approval_request.payload or {}
    peer = (
        ChannelPeer.objects.filter(
            pk=_uuid_or_none(payload.get("peer_id")), workspace=approval_request.workspace
        )
        .only("user_id")
        .first()
    )
    if peer is not None and peer.user_id != getattr(actor, "pk", None):
        raise ToolDecisionForbidden("Only the owner of this contact may approve a message to it.")


def _snapshot_refusal(payload, peer):
    """Why the snapshot no longer matches the world (a closed code), or None."""
    arguments = payload.get("arguments") or {}
    if (
        payload.get("tool") != TOOL_NAME
        or payload.get("arguments_sha256") != arguments_sha256(arguments)
        or not isinstance(arguments.get("text"), str)
        or not 0 < len(arguments["text"]) <= TEXT_MAX_CHARS
    ):
        return SNAPSHOT_CHANGED
    if peer is None:
        return PEER_UNAVAILABLE
    if (
        str(peer.pk) != str(arguments.get("peer"))
        or str(peer.account_id) != str(payload.get("account_id"))
        or peer.account.kind != payload.get("kind")
    ):
        return SNAPSHOT_CHANGED
    return peer_refusal(peer)


def _uuid_or_none(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def create_execution(approval_request):
    """`ToolSpec.create_execution`, inside the approval's transaction. A peer
    revoked, ineligible or on a disabled account since the proposal ends
    the execution `failed` (closed code, audited) right here: the decision
    stands and nothing is ever sent."""
    payload = approval_request.payload or {}
    arguments = payload.get("arguments") or {}
    peer = (
        ChannelPeer.objects.for_actor(
            approval_request.decided_by, workspace=approval_request.workspace
        )
        .select_related("account", "user", "workspace")
        .filter(pk=_uuid_or_none(payload.get("peer_id")))
        .first()
    )
    text = arguments.get("text") if isinstance(arguments.get("text"), str) else ""
    send = ChannelSend.objects.create(
        workspace=approval_request.workspace,
        approval_request=approval_request,
        peer=peer,
        kind=str(payload.get("kind") or "")[:20],
        length=len(text),
    )
    refusal = _snapshot_refusal(payload, peer)
    if refusal is not None:
        _finalize(send, status=Status.FAILED, error_code=refusal)
    return str(send.pk)


def dispatch(send_id):
    """`ToolSpec.dispatch`; a broker failure never propagates (the sweep
    re-publishes a `pending` row -- never a `running` one)."""
    from channels.tasks import run_channel_send

    if settings.CELERY_TASK_ALWAYS_EAGER:
        run_channel_send.delay(send_id)
        return
    try:
        run_channel_send.delay(send_id)
    except Exception:
        logger.exception("Failed to publish channel send %s to the broker", send_id)


# --- execution ---


def _claim(send_id):
    """`pending` -> `running` under a lock on the peer (so two sends to the
    same peer count the daily cap one after the other). A refusal found
    here finalizes the row and returns None."""
    with transaction.atomic():
        send = (
            ChannelSend.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("approval_request")
            .filter(pk=send_id, status=Status.PENDING)
            .first()
        )
        if send is None:
            return None
        peer = (
            ChannelPeer.objects.select_for_update(of=("self",))
            .select_related("account", "user", "workspace")
            .filter(pk=send.peer_id, workspace_id=send.workspace_id)
            .first()
            if send.peer_id
            else None
        )
        payload = send.approval_request.payload or {}
        refusal = _snapshot_refusal(payload, peer)
        if refusal is None and get_adapter(peer.account.kind) is None:
            refusal = NO_ADAPTER
        if refusal is None and _over_daily_cap(peer):
            refusal = RATE_LIMITED
        if refusal is not None:
            _finalize(send, status=Status.FAILED, error_code=refusal)
            return None
        send.status = Status.RUNNING
        send.started_at = timezone.now()
        send.save(update_fields=["status", "started_at", "updated_at"])
        return send, peer, payload["arguments"]["text"]


def run(send_id):
    """Send one approved message, at most once. Never inside an unattended
    run (ADR-019: a flow only proposes the card; even an allowlisted
    `("approval_request", "channel_send")` never covers the send)."""
    deny_if_unattended("external_send", subject=TOOL_NAME)
    claimed = _claim(send_id)
    if claimed is None:
        return None
    send, peer, text = claimed
    adapter = get_adapter(peer.account.kind)
    try:
        adapter.send(peer.account, peer.external_id, text)
    except SendFailed as exc:
        code = exc.code if isinstance(exc.code, str) and _CODE_RE.match(exc.code) else SEND_FAILED
        return _finalize_running(send, status=Status.FAILED, error_code=code)
    except Exception as exc:  # noqa: BLE001 -- whether it went out is unknown
        logger.error("channel send failed: kind=%s error=%s", peer.account.kind, type(exc).__name__)
        return _finalize_running(send, status=Status.UNKNOWN_OUTCOME, error_code=UNKNOWN)
    return _finalize_running(send, status=Status.SUCCEEDED)


def _finalize_running(send, *, status, error_code=""):
    with transaction.atomic():
        locked = (
            ChannelSend.objects.select_for_update(of=("self",))
            .select_related("peer", "peer__account")
            .filter(pk=send.pk, status=Status.RUNNING)
            .first()
        )
        if locked is None:
            return None
        _finalize(locked, status=status, error_code=error_code)
    return status


def _finalize(send, *, status, error_code=""):
    """Terminal write and its `channel.send` audit row (kind, peer hash,
    length, outcome -- never the text or an external id)."""
    send.status = status
    send.error_code = error_code
    send.finished_at = timezone.now()
    send.save(update_fields=["status", "error_code", "finished_at", "updated_at"])
    peer = send.peer
    metadata = {
        "peer": trail.peer_hash(peer.account, peer.external_id) if peer is not None else "",
        "length": send.length,
        "outcome": str(status),
        "error_code": error_code,
    }
    if peer is not None:
        trail.record("channel.send", account=peer.account, resource=send, **metadata)
    else:
        from audit.services import record_audit

        record_audit(
            action="channel.send",
            actor=None,
            actor_type="system",
            workspace=send.workspace,
            resource=send,
            metadata={"kind": send.kind, **metadata},
        )
    if status != Status.SUCCEEDED:
        logger.warning(
            "channel send not delivered: kind=%s outcome=%s code=%s", send.kind, status, error_code
        )


def recover_sends(now=None):
    """The sweep: re-publish `pending` rows whose dispatch was lost; move a
    `running` row whose worker was lost to `unknown_outcome` (never
    re-sent). Returns `(redispatched, lost)`."""
    now = now or timezone.now()
    lost = 0
    stale = list(
        ChannelSend.objects.filter(
            status=Status.RUNNING, started_at__lt=now - RUNNING_LOST_AFTER
        ).values_list("pk", flat=True)
    )
    for send_id in stale:
        with transaction.atomic():
            send = (
                ChannelSend.objects.select_for_update(skip_locked=True, of=("self",))
                .select_related("peer", "peer__account")
                .filter(pk=send_id, status=Status.RUNNING)
                .first()
            )
            if send is None:
                continue
            _finalize(send, status=Status.UNKNOWN_OUTCOME, error_code=WORKER_LOST)
            lost += 1
    pending = list(
        ChannelSend.objects.filter(
            status=Status.PENDING, created_at__lt=now - PENDING_REDISPATCH_AFTER
        ).values_list("pk", flat=True)[:100]
    )
    for send_id in pending:
        dispatch(str(send_id))
    return len(pending), lost


# --- the chat router's vocabulary ---


def _sendable_peers(workspace, actor):
    return (
        ChannelPeer.objects.for_actor(actor, workspace=workspace)
        .select_related("account", "user", "workspace")
        .filter(user=actor, revoked_at__isnull=True, account__enabled=True)
        .exclude(account__kind__in=UNSUPPORTED_KINDS)
    )


def draft_vocabulary(*, workspace, actor):
    """The owner's sendable contacts, shown to `router.connector_args` as
    data so a drafted card can name a real peer: id, kind, display (control
    and format characters stripped again). Never an external id. Only a web
    turn ever reaches it: a channel turn drafts no arguments at all
    (`assistant.services.classify_intent`)."""
    peers = _sendable_peers(workspace, actor).order_by("account__kind", "display")[:50]
    return [
        {
            "peer": str(peer.pk),
            "kind": peer.account.kind,
            "display": trail.clean_display(peer.display),
        }
        for peer in peers
    ]


ASK_WHICH_CONTACT = (
    "Mesajı kime göndereyim? Kişinin adını, eşleştirdiğin hâliyle yazar mısın? Taslak oluşturmadım."
)


def normalize_name(value):
    """Casefolded, NFKC, control/format characters dropped, whitespace
    collapsed -- for comparing a contact's display with the owner's words.
    Strict: keeps the dotted/dotless i distinctions (`fold_name` drops them)."""
    cleaned = trail.clean_display(unicodedata.normalize("NFKC", value or ""))
    if cleaned.endswith("…"):
        cleaned = cleaned[:-1]
    return " ".join(cleaned.casefold().split())


def fold_name(value):
    """`normalize_name` folded for Turkish i: casefolding "İ" yields "i" +
    U+0307 and "I" yields "i" (Turkish reads it as "ı"), so every i --
    dotted, dotless, either case -- folds to a plain "i" on both sides of a
    comparison ("İrem" == "irem" == "IREM", "IŞIK" == "ışık"). Two contacts
    this folds together are told apart by `normalize_name` (`draft_check`)."""
    return normalize_name(value).replace("i\u0307", "i").replace("ı", "i")


def _name_spans(name, said):
    """Where `name` appears in `said` as whole words: a word start and a
    word end (so "Ali" never matches inside "Alice")."""
    pattern = r"(?<!\w)" + re.escape(name) + r"(?!\w)"
    return [match.span() for match in re.finditer(pattern, said)]


def _named(name, said, other_names):
    """`name` appears in `said` somewhere no longer name in `other_names`
    covers ("Ali" inside "Ali Veli" does not count)."""
    longer = set()
    for other_name in other_names:
        if len(other_name) > len(name):
            longer.update(_name_spans(other_name, said))
    return any(
        not any(start >= o_start and end <= o_end for o_start, o_end in longer)
        for start, end in _name_spans(name, said)
    )


def draft_check(*, workspace, actor, arguments, source_text):
    """`tools.home_ports` draft check: the drafted peer must be one the
    owner **named** in their own message -- its display appears in
    `source_text` (normalised, Turkish-i folded, case-insensitive, as whole
    words). Only a sendable peer (`for_actor`, the owner's, unrevoked, on an
    enabled account) is ever accepted. When a longer name of **any** of the
    owner's contacts -- revoked or disabled included, which only ever
    refuses, never picks -- covers every place the drafted one matched
    ("Ali" inside "Ali Veli"), the longer contact is the one the owner
    meant, so the shorter one refuses rather than silently standing in for
    a different person. When the i-fold makes another sendable contact's
    name equal to the drafted one's while their strict spellings differ
    ("İrem" / "Irem"), the owner's strict spelling must name the drafted
    one; otherwise it is ambiguous and refuses. A peer the model picked
    otherwise (e.g. from a hostile display name in the vocabulary) refuses
    with an ask-which-contact text, no card."""
    sendable = list(_sendable_peers(workspace, actor))
    wanted = _uuid_or_none((arguments or {}).get("peer"))
    peer = next((row for row in sendable if row.pk == wanted), None)
    if peer is None:
        return ASK_WHICH_CONTACT
    folded = fold_name(peer.display)
    if len(folded) < 2:
        return ASK_WHICH_CONTACT
    covering = list(
        ChannelPeer.objects.for_actor(actor, workspace=workspace)
        .filter(user=actor)
        .exclude(pk=peer.pk)
        .values_list("display", flat=True)
    )
    if not _named(folded, fold_name(source_text), [fold_name(d) for d in covering]):
        return ASK_WHICH_CONTACT
    strict = normalize_name(peer.display)
    twins = [
        other
        for other in sendable
        if other.pk != peer.pk
        and fold_name(other.display) == folded
        and normalize_name(other.display) != strict
    ]
    if twins and not _named(
        strict, normalize_name(source_text), [normalize_name(d) for d in covering]
    ):
        return ASK_WHICH_CONTACT
    return None


# --- registration ---


def build_spec():
    return ToolSpec(
        name=TOOL_NAME,
        gated=True,
        create_execution=create_execution,
        dispatch=dispatch,
        precheck_request=precheck_request,
        authorize_decision=authorize_decision,
        prepare_payload=prepare_payload,
        describe_request=describe_request,
        describe_execution=describe_execution,
        # Audit-worthy, not memory-worthy (like `ntfy_publish`).
        records_work_log=False,
        label="Kanal mesajı",
        draft_arguments=DraftArguments(
            description=DESCRIPTION,
            argument_serializer=SendArgs,
            data_class=DATA_CLASS_PERSONAL,
        ),
        # ADR-019 decision 3: a flow may name the recipient only as a literal.
        destination_fields=frozenset({"peer"}),
    )


def register():
    from tools.home_ports import register_draft_check, register_draft_vocabulary

    if get_tool(TOOL_NAME) is None:
        register_tool(build_spec())
    register_draft_vocabulary(TOOL_NAME, draft_vocabulary)
    register_draft_check(TOOL_NAME, draft_check)


def unregister():
    """Test-only."""
    from tools.home_ports import unregister_draft_check, unregister_draft_vocabulary

    unregister_tool(TOOL_NAME)
    unregister_draft_vocabulary(TOOL_NAME)
    unregister_draft_check(TOOL_NAME)

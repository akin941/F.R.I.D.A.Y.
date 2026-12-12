"""Owner actions on channels (Phase 16 D1/D2/D8): accounts, peers and
pairing decisions.

Every function here is the owner, a person, over the web channel, in a
personal workspace they own (`core.owner_web.require_owner_web`), and every
write is denied inside an unattended run first (`deny_if_unattended`). Rows
are reached through `for_actor()` only, so another workspace's account,
peer or request is a 404, never a 403. Audit rows carry kind, flags, peer
hashes and outcomes -- never text, secrets or raw external ids.
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from assistant.services import create_conversation
from channels import email_config, hosts, pairing, trail
from channels.kinds import KINDS, default_pairing_mode
from channels.models import ChannelAccount, ChannelPeer, PairingRequest
from core.channels import CHANNEL_EMAIL, CHANNEL_WEB
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from workspaces.models import Workspace


class ChannelServiceError(Exception):
    code = "channel.invalid"
    http_status = 400


class ChannelInvalid(ChannelServiceError):
    """An unknown kind, field or value (400)."""

    code = "channel.invalid"


class ChannelPermissionDenied(ChannelServiceError):
    """Not the owner over the web, or not a personal workspace (403)."""

    code = "channel.permission_denied"
    http_status = 403


class ChannelConflict(ChannelServiceError):
    code = "channel.conflict"
    http_status = 409


class PairingNotPending(ChannelServiceError):
    """The request was already decided or has expired."""

    code = "channel.pairing_not_pending"
    http_status = 409


class PairingCodeMismatch(ChannelServiceError):
    code = "channel.pairing_code_mismatch"
    http_status = 400


class PairingLocked(ChannelServiceError):
    """Too many wrong codes on this account: approvals wait an hour."""

    code = "channel.pairing_locked"
    http_status = 423


def require_channel_owner(*, actor, workspace, channel, effect=None):
    """`effect` set: a write, denied inside an unattended run first."""
    if effect:
        deny_if_unattended(effect)
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise ChannelPermissionDenied(str(exc)) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise ChannelPermissionDenied("Channels belong to the personal workspace.")


# --- accounts ---


def list_accounts(*, actor, workspace, channel):
    require_channel_owner(actor=actor, workspace=workspace, channel=channel)
    return ChannelAccount.objects.for_actor(actor, workspace=workspace).order_by("kind")


def create_account(*, actor, workspace, channel, kind):
    require_channel_owner(actor=actor, workspace=workspace, channel=channel, effect="channel_write")
    if kind not in KINDS:
        raise ChannelInvalid("Unknown channel kind.")
    try:
        with transaction.atomic():
            account = ChannelAccount.objects.create(
                workspace=workspace, kind=kind, pairing_mode=default_pairing_mode(kind)
            )
    except IntegrityError:
        raise ChannelConflict("This workspace already has an account of this kind.") from None
    trail.record(
        "channel.account.created",
        account=account,
        actor=actor,
        enabled=account.enabled,
        personal=account.personal,
        pairing_mode=account.pairing_mode,
    )
    return account


_ACCOUNT_FIELDS = ("enabled", "personal", "pairing_mode")
# Email only (D6): the non-secret connection settings, kept in `state`.
EMAIL_SETTINGS_FIELD = "email"


def _update_email_settings(account, raw, *, actor):
    """Validate and store an email account's settings (hosts, ports, user,
    own address, folder, SMTP security, Phase 20's `idle`). A change of a
    connection setting resets the IMAP cursor, so the next poll starts at
    the folder's end; an `idle`-only change never does. Audited as a flag only --
    no host, user or address in the row. Returns whether anything changed."""
    try:
        cleaned = email_config.clean_settings(raw)
    except email_config.SettingsInvalid as exc:
        raise ChannelInvalid(str(exc)) from None
    # Review fix 1: the passwords go to these hosts, so each must be a DNS
    # name with only public addresses (resolved again at connect time).
    for field in ("imap_host", "smtp_host"):
        try:
            hosts.check_public_host(cleaned[field])
        except hosts.HostRefused as exc:
            raise ChannelInvalid(f"{field} must be a public host name ({exc.code}).") from None
    with transaction.atomic():
        locked = ChannelAccount.objects.select_for_update().get(pk=account.pk)
        state = dict(locked.state or {})
        previous = email_config.account_settings(locked)
        if previous == cleaned:
            return False
        state[email_config.STATE_SETTINGS] = cleaned
        if email_config.connection_settings(previous) != email_config.connection_settings(cleaned):
            # New connection facts: a new cursor, and IDLE is tried afresh.
            for key in (
                *email_config.CURSOR_KEYS,
                email_config.STATE_AUTH_ABSENT,
                *email_config.IDLE_STATE_KEYS,
            ):
                state.pop(key, None)
        elif cleaned["idle"] == email_config.IDLE_AUTO:
            # Phase 20 D7: only `idle` changed (never resets the cursor);
            # turning it back on tries IDLE now, not after a fallback window.
            for key in email_config.IDLE_STATE_KEYS:
                state.pop(key, None)
        locked.state = state
        locked.save(update_fields=["state", "updated_at"])
        trail.record("channel.account.updated", account=locked, actor=actor, email_settings=True)
    return True


def update_account(*, actor, channel, account_id, changes):
    """`changes` may set `enabled`, `personal` (the owner's flag: a
    non-personal account's turns are empty-context, D1) and
    `pairing_mode`; on an email account also `email` (its connection
    settings, D6). Audited once with the changed fields; no change, no
    row."""
    account = ChannelAccount.objects.for_actor(actor).filter(pk=account_id).first()
    if account is None:
        return None
    require_channel_owner(
        actor=actor, workspace=account.workspace, channel=channel, effect="channel_write"
    )
    email_settings = None
    if isinstance(changes, dict) and EMAIL_SETTINGS_FIELD in changes:
        if account.kind != CHANNEL_EMAIL:
            raise ChannelInvalid("Only an email account has email settings.")
        changes = dict(changes)
        email_settings = changes.pop(EMAIL_SETTINGS_FIELD)
    if not isinstance(changes, dict) or not set(changes) <= set(_ACCOUNT_FIELDS):
        raise ChannelInvalid("Only enabled, personal and pairing_mode can change.")
    for flag in ("enabled", "personal"):
        if flag in changes and not isinstance(changes[flag], bool):
            raise ChannelInvalid(f"{flag} must be true or false.")
    if (
        "pairing_mode" in changes
        and changes["pairing_mode"] not in ChannelAccount.PairingMode.values
    ):
        raise ChannelInvalid("Unknown pairing mode.")
    with transaction.atomic():
        if email_settings is not None:
            _update_email_settings(account, email_settings, actor=actor)
        locked = ChannelAccount.objects.select_for_update().get(pk=account.pk)
        changed = {
            field: changes[field]
            for field in _ACCOUNT_FIELDS
            if field in changes and getattr(locked, field) != changes[field]
        }
        if not changed:
            return locked
        for field, value in changed.items():
            setattr(locked, field, value)
        locked.save(update_fields=[*changed, "updated_at"])
        trail.record("channel.account.updated", account=locked, actor=actor, **changed)
        if changed.get("personal") is False:
            _rotate_peer_conversations(locked, actor=actor)
    return locked


def _rotate_peer_conversations(account, *, actor):
    """Review fix 3: personal -> non-personal gives every peer a new,
    private conversation, so no earlier full-context history reaches an
    empty-context turn. The old conversation stays (ADR-009)."""
    for peer in ChannelPeer.objects.select_for_update().filter(account=account):
        peer.conversation = create_conversation(
            workspace=account.workspace,
            actor=actor,
            title=f"{account.get_kind_display()}: {peer.display or 'peer'}",
            private=True,
            channel=account.kind,
        )
        peer.save(update_fields=["conversation", "updated_at"])
        trail.record(
            "channel.peer.conversation_rotated",
            account=account,
            actor=actor,
            resource=peer,
            peer=trail.peer_hash(account, peer.external_id),
        )


# --- peers ---


def list_peers(*, actor, workspace, channel):
    require_channel_owner(actor=actor, workspace=workspace, channel=channel)
    return (
        ChannelPeer.objects.for_actor(actor, workspace=workspace)
        .select_related("account")
        .order_by("-paired_at")
    )


def revoke_peer(*, actor, channel, peer_id):
    """The peer is silenced from now on; its Conversation stays (ADR-009).
    Idempotent: revoking a revoked peer writes nothing."""
    peer = ChannelPeer.objects.for_actor(actor).filter(pk=peer_id).select_related("account").first()
    if peer is None:
        return None
    require_channel_owner(
        actor=actor, workspace=peer.workspace, channel=channel, effect="channel_write"
    )
    now = timezone.now()
    updated = ChannelPeer.objects.filter(pk=peer.pk, revoked_at__isnull=True).update(
        revoked_at=now, updated_at=now
    )
    peer.refresh_from_db()
    if updated:
        trail.record(
            "channel.peer.revoked",
            account=peer.account,
            actor=actor,
            resource=peer,
            peer=trail.peer_hash(peer.account, peer.external_id),
        )
    return peer


def revoke_own_linked_peers(*, actor, channel, workspace, kind):
    """Telegram's web "unlink" (MVP 9, Phase 16 D3): the user revokes the
    peers they linked themselves on `workspace`'s `kind` account. Web only,
    the personal workspace's own user (the person who minted the link code,
    who need not be the install owner), denied inside an unattended run.
    Returns the number revoked; each is audited like `revoke_peer`."""
    deny_if_unattended("channel_write")
    if channel != CHANNEL_WEB:
        raise ChannelPermissionDenied("Only a web session can do this.")
    if workspace.type != Workspace.Type.PERSONAL or str(workspace.owner_id) != str(actor.pk):
        raise ChannelPermissionDenied("Channels belong to the personal workspace.")
    now = timezone.now()
    revoked = 0
    peers = ChannelPeer.objects.for_actor(actor, workspace=workspace).filter(
        account__kind=kind, user=actor, revoked_at__isnull=True
    )
    for peer in peers.select_related("account"):
        if ChannelPeer.objects.filter(pk=peer.pk, revoked_at__isnull=True).update(
            revoked_at=now, updated_at=now
        ):
            revoked += 1
            trail.record(
                "channel.peer.revoked",
                account=peer.account,
                actor=actor,
                resource=peer,
                peer=trail.peer_hash(peer.account, peer.external_id),
                via="unlink",
            )
    return revoked


# --- pairing decisions ---


def list_pairing_requests(*, actor, workspace, channel):
    require_channel_owner(actor=actor, workspace=workspace, channel=channel)
    requests = PairingRequest.objects.for_actor(actor, workspace=workspace)
    pairing.expire_stale(requests)
    return requests.filter(status=PairingRequest.Status.PENDING).select_related("account")


def _pending_request(actor, request_id):
    return (
        PairingRequest.objects.for_actor(actor)
        .filter(pk=request_id)
        .select_related("account", "workspace")
        .first()
    )


def approve_pairing(*, actor, channel, request_id, code):
    """Pair the sender if `code` matches (constant time). A wrong code
    counts against the account; the fifth locks approvals for an hour.
    Creates the `ChannelPeer` and its Conversation (`private` unless the
    account is personal)."""
    request = _pending_request(actor, request_id)
    if request is None:
        return None
    require_channel_owner(
        actor=actor, workspace=request.workspace, channel=channel, effect="channel_pairing"
    )
    if request.account.kind == CHANNEL_EMAIL:
        # D6: the owner typing the code they were shown proves nothing about
        # the address; only the mail sent from it does.
        raise ChannelInvalid("An email pairing completes when the code arrives by mail.")
    now = timezone.now()
    refusal = None
    with transaction.atomic():
        account = ChannelAccount.objects.select_for_update().get(pk=request.account_id)
        request = PairingRequest.objects.select_for_update().get(pk=request.pk)
        if account.pairing_locked_until and account.pairing_locked_until > now:
            raise PairingLocked("Too many wrong codes; try again later.")
        if request.status != PairingRequest.Status.PENDING or request.expires_at <= now:
            refusal = PairingNotPending("This pairing request is no longer pending.")
        elif not pairing.code_matches(code, request.code_hash):
            account.pairing_failed_attempts += 1
            locked = account.pairing_failed_attempts >= pairing.MAX_WRONG_CODES
            if locked:
                account.pairing_locked_until = now + pairing.LOCK_DURATION
                account.pairing_failed_attempts = 0
            account.save(
                update_fields=["pairing_failed_attempts", "pairing_locked_until", "updated_at"]
            )
            trail.record(
                "channel.pairing.code_rejected",
                account=account,
                actor=actor,
                resource=request,
                locked=locked,
            )
            if locked:
                trail.record("channel.pairing.locked", account=account, actor=actor)
            refusal = (
                PairingLocked("Too many wrong codes; try again later.")
                if locked
                else PairingCodeMismatch("The code does not match.")
            )
        else:
            peer = pair_request(account, request, actor=actor, now=now)
    if request.status == PairingRequest.Status.PENDING and request.expires_at <= now:
        pairing.expire_stale(PairingRequest.objects.filter(pk=request.pk), now=now)
    if refusal is not None:
        raise refusal
    return peer


def pair_request(account, request, *, actor, now):
    """Create (or re-pair) the request's peer and its Conversation; the
    caller holds the account and request row locks."""
    conversation = create_conversation(
        workspace=account.workspace,
        actor=actor,
        title=f"{account.get_kind_display()}: {request.display or 'peer'}",
        private=not account.personal,
        channel=account.kind,
    )
    peer, created = ChannelPeer.objects.get_or_create(
        account=account,
        external_id=request.external_id,
        defaults={
            "workspace_id": account.workspace_id,
            "display": request.display,
            "user": actor,
            "conversation": conversation,
            "paired_at": now,
        },
    )
    if not created:
        # A revoked peer paired again keeps its id; the new conversation
        # starts clean (the old one stays, ADR-009).
        peer.revoked_at = None
        peer.paired_at = now
        peer.conversation = conversation
        peer.user = actor
        peer.save(update_fields=["revoked_at", "paired_at", "conversation", "user", "updated_at"])
    request.status = PairingRequest.Status.APPROVED
    request.decided_at = now
    request.code_display = ""
    request.save(update_fields=["status", "decided_at", "code_display", "updated_at"])
    account.pairing_failed_attempts = 0
    account.save(update_fields=["pairing_failed_attempts", "updated_at"])
    trail.record(
        "channel.pairing.approved",
        account=account,
        actor=actor,
        resource=request,
        peer=trail.peer_hash(account, request.external_id),
    )
    return peer


def start_email_pairing(*, actor, channel, account_id, address):
    """D6: the owner starts pairing one address on an email account.
    Returns `(request, code)`; the code is shown once (only its sha256 is
    kept) and the owner mails it from `address` within the hour
    (`channels.email_pairing.pair_by_mail`). A new start for the same
    address replaces its pending request; the account's pending cap and
    the wrong-code lock apply as for chat kinds (D2)."""
    account = ChannelAccount.objects.for_actor(actor).filter(pk=account_id).first()
    if account is None:
        return None
    require_channel_owner(
        actor=actor, workspace=account.workspace, channel=channel, effect="channel_pairing"
    )
    if account.kind != CHANNEL_EMAIL:
        raise ChannelInvalid("Only an email account is paired from the web.")
    cleaned = email_config.clean_address(address)
    if cleaned is None:
        raise ChannelInvalid("Enter one email address.")
    settings_ = email_config.account_settings(account)
    if settings_ is not None and settings_["address"] == cleaned:
        raise ChannelInvalid("Friday's own address cannot be paired.")
    now = timezone.now()
    with transaction.atomic():
        locked = ChannelAccount.objects.select_for_update().get(pk=account.pk)
        if locked.pairing_locked_until and locked.pairing_locked_until > now:
            raise PairingLocked("Too many wrong codes; try again later.")
        if ChannelPeer.objects.filter(
            account=locked, external_id=cleaned, revoked_at__isnull=True
        ).exists():
            raise ChannelConflict("This address is already paired.")
        pairing.expire_stale(locked.pairing_requests.all(), now=now)
        pending = locked.pairing_requests.filter(status=PairingRequest.Status.PENDING)
        same_address = list(pending.filter(external_id=cleaned))
        others = list(pending.exclude(external_id=cleaned).order_by("created_at", "pk"))
        # Room for the new request under the cap: the oldest others go.
        overflow = max(0, len(others) + 1 - pairing.MAX_PENDING_PER_ACCOUNT)
        for old in same_address + others[:overflow]:
            PairingRequest.objects.filter(pk=old.pk).update(
                status=PairingRequest.Status.EXPIRED, code_display="", updated_at=now
            )
            trail.record(
                "channel.pairing.replaced",
                account=locked,
                actor=actor,
                resource=old,
                peer=trail.peer_hash(locked, old.external_id),
            )
        code = pairing.new_code()
        request = PairingRequest.objects.create(
            workspace_id=locked.workspace_id,
            account=locked,
            external_id=cleaned,
            display=email_config.masked(cleaned),
            code_hash=pairing.hash_code(code),
            expires_at=now + pairing.PAIRING_TTL,
        )
        trail.record(
            "channel.pairing.requested",
            account=locked,
            actor=actor,
            resource=request,
            peer=trail.peer_hash(locked, cleaned),
            mode="owner_email",
        )
    request.account = locked
    return request, pairing.format_code(code)


def deny_pairing(*, actor, channel, request_id):
    request = _pending_request(actor, request_id)
    if request is None:
        return None
    require_channel_owner(
        actor=actor, workspace=request.workspace, channel=channel, effect="channel_pairing"
    )
    now = timezone.now()
    updated = PairingRequest.objects.filter(
        pk=request.pk, status=PairingRequest.Status.PENDING
    ).update(status=PairingRequest.Status.DENIED, decided_at=now, code_display="", updated_at=now)
    if not updated:
        raise PairingNotPending("This pairing request is no longer pending.")
    request.refresh_from_db()
    trail.record(
        "channel.pairing.denied",
        account=request.account,
        actor=actor,
        resource=request,
        peer=trail.peer_hash(request.account, request.external_id),
    )
    return request


def pair_linked_peer(*, account, external_id, user, conversation, display=""):
    """The second pairing path (D2): Telegram's web-minted `/link <code>`
    already proved the owner holds the chat, so the peer is created without
    a request. Wired by the Telegram move onto `channels` (D3); the caller
    has validated the link code and the user's membership."""
    now = timezone.now()
    with transaction.atomic():
        peer, created = ChannelPeer.objects.get_or_create(
            account=account,
            external_id=external_id,
            defaults={
                "workspace_id": account.workspace_id,
                "display": trail.clean_display(display),
                "user": user,
                "conversation": conversation,
                "paired_at": now,
            },
        )
        if not created:
            peer.revoked_at = None
            peer.paired_at = now
            peer.conversation = conversation
            peer.user = user
            peer.save(
                update_fields=["revoked_at", "paired_at", "conversation", "user", "updated_at"]
            )
        trail.record(
            "channel.pairing.linked",
            account=account,
            actor=user,
            resource=peer,
            peer=trail.peer_hash(account, external_id),
        )
    return peer

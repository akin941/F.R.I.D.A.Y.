"""Sender pairing (Phase 16 D2).

A chat sender nobody paired gets a `PairingRequest`; the owner approves it
on the web by typing the 8-character code the sender was shown (`reply`
mode) or the web shows (`silent` mode). Rules:

- one pending request per sender, and a new one only after the old one
  expired (no re-send within the hour);
- at most `MAX_PENDING_PER_ACCOUNT` pending per account: the next one
  replaces the oldest, so strangers cannot block a real pairing;
- the code is compared in constant time against its sha256;
  `MAX_WRONG_CODES` wrong codes on one account lock approvals for
  `LOCK_DURATION` (audited, preflight WARN). Senders never type codes;
- email senders never create a request (owner-initiated pairing, D6).
"""

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.utils import timezone

from channels import trail
from channels.kinds import CHAT_KINDS, PAIRING_SILENT
from channels.models import PairingRequest

# No 0/O, 1/I/L: read aloud or retyped without ambiguity.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
PAIRING_TTL = timedelta(hours=1)
MAX_PENDING_PER_ACCOUNT = 10
MAX_WRONG_CODES = 5
LOCK_DURATION = timedelta(hours=1)

PAIRING_NOTICE = "Pairing code {code} — ask the owner to approve it."


def new_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def format_code(code):
    return f"{code[:4]}-{code[4:]}"


def normalize_code(raw):
    if not isinstance(raw, str):
        return ""
    return "".join(ch for ch in raw.upper() if ch.isalnum())


def hash_code(code):
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()


def code_matches(raw, code_hash):
    return hmac.compare_digest(hash_code(raw), code_hash or "")


def expire_stale(queryset, *, now=None):
    """Mark pending requests past `expires_at` as expired (audited per row)."""
    now = now or timezone.now()
    # Review fix 5: no shown code outlives its request's hour.
    queryset.filter(expires_at__lte=now).exclude(code_display="").update(code_display="")
    expired = 0
    for request in queryset.filter(
        status=PairingRequest.Status.PENDING, expires_at__lte=now
    ).select_related("account", "account__workspace"):
        updated = PairingRequest.objects.filter(
            pk=request.pk, status=PairingRequest.Status.PENDING
        ).update(status=PairingRequest.Status.EXPIRED, code_display="", updated_at=now)
        if updated:
            expired += 1
            trail.record(
                "channel.pairing.expired",
                account=request.account,
                resource=request,
                peer=trail.peer_hash(request.account, request.external_id),
            )
    return expired


def request_pairing(account, *, external_id, display="", now=None):
    """An unknown direct sender wrote to `account`; the caller holds a row
    lock on the account. Returns the formatted code to send back (`reply`
    mode), or None when nothing is to be said: an email sender, a sender
    whose request is still pending, or a `silent` account."""
    if account.kind not in CHAT_KINDS:
        return None
    now = now or timezone.now()
    expire_stale(account.pairing_requests.all(), now=now)
    pending = account.pairing_requests.filter(status=PairingRequest.Status.PENDING)
    if pending.filter(external_id=external_id).exists():
        return None
    # A sender the owner denied within the last PAIRING_TTL waits it out:
    # silence, no new request, no notice. An expired or replaced request
    # allows a new one at once (the pending cap and the notice limit bound
    # the spam).
    if account.pairing_requests.filter(
        external_id=external_id,
        status=PairingRequest.Status.DENIED,
        decided_at__gt=now - PAIRING_TTL,
    ).exists():
        return None
    open_requests = list(pending.order_by("created_at", "pk"))
    while len(open_requests) >= MAX_PENDING_PER_ACCOUNT:
        oldest = open_requests.pop(0)
        PairingRequest.objects.filter(pk=oldest.pk).update(
            status=PairingRequest.Status.EXPIRED, code_display="", updated_at=now
        )
        trail.record(
            "channel.pairing.replaced",
            account=account,
            resource=oldest,
            peer=trail.peer_hash(account, oldest.external_id),
        )
    code = new_code()
    silent = account.pairing_mode == PAIRING_SILENT
    request = PairingRequest.objects.create(
        workspace_id=account.workspace_id,
        account=account,
        external_id=external_id,
        display=trail.clean_display(display),
        code_hash=hash_code(code),
        code_display=format_code(code) if silent else "",
        expires_at=now + PAIRING_TTL,
    )
    trail.record(
        "channel.pairing.requested",
        account=account,
        resource=request,
        peer=trail.peer_hash(account, external_id),
        mode=account.pairing_mode,
    )
    return None if silent else format_code(code)

"""Owner-initiated email pairing (Phase 16 D6, D2, N4).

An unknown email sender never creates a request and never gets a reply.
Instead the owner starts pairing on the web for one address
(`channels.services.start_email_pairing`): the web shows an 8-character
code once (only its sha256 is stored), and the owner mails it from that
address within the hour -- in the subject or the first line of the body.
The adapter only stores mail from such an address when it passes the N4
authentication check; `pair_by_mail` then compares the code in constant
time. A mail from the pending address carrying a code-shaped token that
is not the code counts as a wrong code on that request; the
`MAX_WRONG_CODES`th expires the request (the owner starts a new one). A
mail with no code-shaped token counts for nothing. While the account is
locked by wrong web codes (D2), pairing mail is ignored. Matching
mail pairs the address; nothing is sent back (branch 5 sends replies to
paired turns only) -- the owner sees the peer on the web.
"""

import re

from django.db import transaction
from django.utils import timezone

from channels import pairing, trail
from channels.models import ChannelAccount, InboundMessage, PairingRequest

# 8 characters of the pairing alphabet, optionally split 4-4 by a hyphen.
_CODE_RE = re.compile(r"(?<![A-Z0-9])([A-HJKMNP-Z2-9]{4})-?([A-HJKMNP-Z2-9]{4})(?![A-Z0-9])")
MAX_CANDIDATES = 5


def code_candidates(subject, body):
    """Code-shaped tokens in the subject and the first non-empty body line."""
    first_line = next((line for line in (body or "").splitlines() if line.strip()), "")
    found = []
    for source in (subject or "", first_line):
        for match in _CODE_RE.finditer(source.upper()):
            found.append(match.group(1) + match.group(2))
            if len(found) >= MAX_CANDIDATES:
                return found
    return found


def pair_by_mail(account, row):
    """An email from an address with no peer. Returns the outcome:
    `pairing` when it was a pairing mail (matched or not), else
    `unknown_sender` (silence either way)."""
    from channels.services import pair_request

    now = timezone.now()
    with transaction.atomic():
        locked = ChannelAccount.objects.select_for_update().get(pk=account.pk)
        pairing.expire_stale(locked.pairing_requests.all(), now=now)
        request = (
            PairingRequest.objects.select_for_update()
            .filter(
                account=locked,
                external_id=row.external_id,
                status=PairingRequest.Status.PENDING,
                expires_at__gt=now,
            )
            .first()
        )
        if request is None:
            return InboundMessage.Outcome.UNKNOWN_SENDER
        peer_hash = trail.peer_hash(locked, row.external_id)
        if locked.pairing_locked_until and locked.pairing_locked_until > now:
            trail.record(
                "channel.pairing.mail_ignored", account=locked, peer=peer_hash, reason="locked"
            )
            return InboundMessage.Outcome.PAIRING
        candidates = code_candidates(row.subject, row.text)
        # Every candidate is compared, so the time taken does not depend on
        # which one matched.
        matches = [pairing.code_matches(code, request.code_hash) for code in candidates]
        if any(matches):
            owner = locked.workspace.owner
            pair_request(locked, request, actor=owner, now=now)
            trail.record("channel.pairing.mail_matched", account=locked, peer=peer_hash)
            return InboundMessage.Outcome.PAIRING
        if not candidates:
            # Review fix 4: an ordinary mail without a code-shaped token is
            # no attempt; it changes nothing.
            return InboundMessage.Outcome.PAIRING
        request.failed_attempts += 1
        expired = request.failed_attempts >= pairing.MAX_WRONG_CODES
        update = ["failed_attempts", "updated_at"]
        if expired:
            # This request is spent (the owner starts a new one); the
            # account's other requests and web approvals are untouched.
            request.status = PairingRequest.Status.EXPIRED
            request.decided_at = now
            update += ["status", "decided_at"]
        request.save(update_fields=update)
        trail.record(
            "channel.pairing.code_rejected",
            account=locked,
            resource=request,
            peer=peer_hash,
            expired=expired,
            via="mail",
        )
    return InboundMessage.Outcome.PAIRING

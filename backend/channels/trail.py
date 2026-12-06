"""Audit and log hygiene for channels (Phase 16 D1).

No message text, no secret and no raw external id ever reaches an audit
row or a log line: a peer is named by `peer_hash` -- the 12-hex prefix of
an HMAC-SHA256 over the account id and the external id, keyed from
SECRET_KEY (so a short, guessable id such as a chat number cannot be
recovered from an audit row by hashing candidates).
"""

import unicodedata

from django.utils.crypto import salted_hmac

from audit.services import record_audit

PEER_HASH_CHARS = 12
DISPLAY_MAX_CHARS = 64


# Fixed salt: the HMAC key is derived from SECRET_KEY, so a short, guessable
# id (a chat number) cannot be brute-forced from an audit row alone.
_PEER_HASH_SALT = "friday.channels.peer_hash"


def peer_hash(account, external_id):
    digest = salted_hmac(
        _PEER_HASH_SALT, f"{account.pk}:{external_id}", algorithm="sha256"
    ).hexdigest()
    return digest[:PEER_HASH_CHARS]


def clean_display(value):
    """A sender label for the owner's lists: control and format characters
    dropped, whitespace collapsed, truncated. Shown as text, never
    interpreted."""
    if not isinstance(value, str):
        return ""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in value
        if ch.isspace() or not unicodedata.category(ch).startswith("C")
    )
    cleaned = " ".join(kept.split())
    if len(cleaned) > DISPLAY_MAX_CHARS:
        cleaned = cleaned[: DISPLAY_MAX_CHARS - 1] + "…"
    return cleaned


def record(action, *, account, actor=None, resource=None, **metadata):
    """One `channel.*` audit row. `metadata` holds bookkeeping only (kind,
    peer hash, lengths, outcome, flags) -- callers never pass text or ids."""
    record_audit(
        action=action,
        actor=actor,
        actor_type="human" if actor is not None else "system",
        workspace=account.workspace,
        resource=resource or account,
        metadata={"kind": account.kind, **metadata},
    )

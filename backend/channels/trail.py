"""Audit and log hygiene for channels (Phase 16 D1).

No message text, no secret and no raw external id ever reaches an audit
row or a log line: a peer is named by `peer_hash` -- a sha256 prefix over
the account id and the external id (salted per account, so a short,
guessable id such as a chat number is not a lookup key across accounts).
"""

import hashlib
import unicodedata

from audit.services import record_audit

PEER_HASH_CHARS = 12
DISPLAY_MAX_CHARS = 64


def peer_hash(account, external_id):
    digest = hashlib.sha256(f"{account.pk}:{external_id}".encode()).hexdigest()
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

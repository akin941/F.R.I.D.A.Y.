"""Encryption at rest for stored secrets (Phase 15 D2, v2-d7).

Fernet with `FRIDAY_CREDENTIAL_KEY` (urlsafe base64, 32 bytes), rotated
through `FRIDAY_CREDENTIAL_KEY_PREVIOUS`: new values are encrypted with
the current key; values made with the previous one still decrypt until
`manage.py rotate_credential_key` re-encrypts them. The keys live only in
the environment (backed up with the age key), never in Postgres. Reads
`django.conf.settings` only; imports nothing of ours.
"""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings


class CredentialKeyMissing(Exception):
    """No usable current key (unset or malformed)."""

    code = "credential_key_missing"


class Undecryptable(Exception):
    """A stored value no configured key can read (the key changed)."""

    code = "undecryptable"


def _key(raw):
    raw = raw or ""
    if not raw:
        return None
    try:
        return Fernet(raw.encode() if isinstance(raw, str) else raw)
    except (ValueError, TypeError):
        return None


def _fernet() -> MultiFernet:
    current = _key(getattr(settings, "FRIDAY_CREDENTIAL_KEY", ""))
    if current is None:
        raise CredentialKeyMissing()
    previous = _key(getattr(settings, "FRIDAY_CREDENTIAL_KEY_PREVIOUS", ""))
    return MultiFernet([current, previous] if previous is not None else [current])


def previous_key_invalid() -> bool:
    """FRIDAY_CREDENTIAL_KEY_PREVIOUS is set but not a usable key."""
    raw = getattr(settings, "FRIDAY_CREDENTIAL_KEY_PREVIOUS", "") or ""
    return bool(raw) and _key(raw) is None


def key_configured() -> bool:
    try:
        _fernet()
    except CredentialKeyMissing:
        return False
    return True


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    """Raises `CredentialKeyMissing` or `Undecryptable`; never includes the
    token or the value in the exception."""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise Undecryptable() from None


def rotate(token: str) -> str:
    """Re-encrypt under the current key (a value made with the previous one
    becomes readable without it). Raises like `decrypt`."""
    try:
        return _fernet().rotate(token.encode()).decode()
    except InvalidToken:
        raise Undecryptable() from None

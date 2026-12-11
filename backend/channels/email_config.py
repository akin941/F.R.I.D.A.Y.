"""Email channel settings (Phase 16 D6): the owner's non-secret
connection facts, kept in `ChannelAccount.state["email"]`, and the state
keys the email adapter writes. Pure validation -- no network, no vault --
so the owner services, views and preflight can use it without importing
the adapter (and with it the credential vault).
"""

import re
import unicodedata
from datetime import datetime

STATE_SETTINGS = "email"
STATE_UIDVALIDITY = "email_uidvalidity"
STATE_LAST_UID = "email_last_uid"
STATE_AUTH_ABSENT = "email_auth_results_absent"
CURSOR_KEYS = (STATE_UIDVALIDITY, STATE_LAST_UID)
# Phase 20 D7 (ADR-024 decision 6): IMAP IDLE. ISO-8601 instants until which
# the account polls instead (the server lacks IDLE: 24 h; repeated early
# session failures: 1 h), and the count of those early failures.
STATE_IDLE_UNSUPPORTED_UNTIL = "email_idle_unsupported_until"
STATE_IDLE_BACKOFF_UNTIL = "email_idle_backoff_until"
STATE_IDLE_FAILURES = "email_idle_failures"
IDLE_STATE_KEYS = (STATE_IDLE_UNSUPPORTED_UNTIL, STATE_IDLE_BACKOFF_UNTIL, STATE_IDLE_FAILURES)
IDLE_AUTO = "auto"
IDLE_OFF = "off"
IDLE_CHOICES = (IDLE_AUTO, IDLE_OFF)

SECURITY_SSL = "ssl"
SECURITY_STARTTLS = "starttls"

_HOST_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_ADDRESS_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9.-]{1,253}$")
_AUTHSERV_RE = re.compile(r"^[a-z0-9.-]{1,253}$")


# --- settings (non-secret account state) ---

SETTINGS_FIELDS = (
    "imap_host",
    "imap_port",
    "username",
    "address",
    "folder",
    "smtp_host",
    "smtp_port",
    "smtp_security",
    "smtp_username",
    "authserv_id",
    "idle",
)
# The owner's IDLE choice is not a connection setting: changing it never
# resets the IMAP cursor (`connection_settings`).
NON_CONNECTION_FIELDS = ("idle",)
REQUIRED_SETTINGS = ("imap_host", "username", "address", "smtp_host")
DEFAULTS = {
    "imap_port": 993,
    "folder": "INBOX",
    "smtp_port": 465,
    "smtp_security": SECURITY_SSL,
    "smtp_username": "",
    "authserv_id": "",
    "idle": IDLE_AUTO,
}


class SettingsInvalid(ValueError):
    """A closed, owner-facing phrase naming the field; never the value."""


def clean_address(value):
    """A lowercased single mailbox address, or None."""
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    if not _ADDRESS_RE.match(value):
        return None
    domain = value.split("@", 1)[1]
    if not _HOST_RE.match(domain):
        return None
    return value


def _host(value, field):
    if not isinstance(value, str) or not _HOST_RE.match(value.strip().lower()):
        raise SettingsInvalid(f"{field} must be a host name.")
    return value.strip().lower()


def _port(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise SettingsInvalid(f"{field} must be a port number.")
    return value


def _folder(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 100
        or not value.isascii()
        or any(not ch.isprintable() for ch in value)
    ):
        raise SettingsInvalid("folder must be a printable ASCII folder name.")
    return value.strip()


def _username(value, field, *, required):
    if not isinstance(value, str) or len(value) > 320 or any(not ch.isprintable() for ch in value):
        raise SettingsInvalid(f"{field} must be printable text.")
    value = value.strip()
    if required and not value:
        raise SettingsInvalid(f"{field} is required.")
    return value


def clean_settings(raw):
    """The owner's email settings, validated and completed with defaults.
    Raises `SettingsInvalid`."""
    if not isinstance(raw, dict) or not set(raw) <= set(SETTINGS_FIELDS):
        raise SettingsInvalid("Unknown email setting.")
    merged = {**DEFAULTS, **raw}
    for field in REQUIRED_SETTINGS:
        if not merged.get(field):
            raise SettingsInvalid(f"{field} is required.")
    address = clean_address(merged["address"])
    if address is None:
        raise SettingsInvalid("address must be an email address.")
    security = merged["smtp_security"]
    if security not in (SECURITY_SSL, SECURITY_STARTTLS):
        raise SettingsInvalid("smtp_security must be ssl or starttls.")
    authserv = merged["authserv_id"]
    if not isinstance(authserv, str) or (
        authserv and not _AUTHSERV_RE.match(authserv.strip().lower())
    ):
        raise SettingsInvalid("authserv_id must be a host name.")
    if not isinstance(merged["idle"], str) or merged["idle"] not in IDLE_CHOICES:
        raise SettingsInvalid("idle must be auto or off.")
    return {
        "imap_host": _host(merged["imap_host"], "imap_host"),
        "imap_port": _port(merged["imap_port"], "imap_port"),
        "username": _username(merged["username"], "username", required=True),
        "address": address,
        "folder": _folder(merged["folder"]),
        "smtp_host": _host(merged["smtp_host"], "smtp_host"),
        "smtp_port": _port(merged["smtp_port"], "smtp_port"),
        "smtp_security": security,
        "smtp_username": _username(merged["smtp_username"], "smtp_username", required=False),
        "authserv_id": authserv.strip().lower(),
        "idle": merged["idle"],
    }


def connection_settings(settings_):
    """The settings without the owner's non-connection choices (`idle`):
    what an IMAP cursor belongs to. None stays None."""
    if settings_ is None:
        return None
    return {k: v for k, v in settings_.items() if k not in NON_CONNECTION_FIELDS}


def account_settings(account):
    """The account's validated settings, or None when not configured."""
    raw = (account.state or {}).get(STATE_SETTINGS)
    try:
        return clean_settings(raw) if raw else None
    except SettingsInvalid:
        return None


def state_instant(account, key):
    """The aware datetime stored as ISO-8601 under `key` in the account's
    state, or None (absent, malformed or naive)."""
    value = (account.state or {}).get(key)
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def masked(address):
    """`a…@example.com`: enough for the owner to recognise an address in a
    list, without printing it whole."""
    local, _, domain = (address or "").partition("@")
    return f"{local[:1]}…@{domain}" if local and domain else ""


# Phase 20 D6 (ADR-024 decision 6): the subject of a message Friday starts
# itself (`channel_send` to an email peer). Here, not in the adapter, so
# `channels.send` validates it without importing the credential vault.
NEW_SUBJECT_MAX_CHARS = 120
NEW_SUBJECT_DEFAULT = "Friday"
# The start of an RFC 2047 encoded-word: a mail client would decode
# `=?utf-8?b?...?=` into text other than what the owner approved.
ENCODED_WORD_MARKER = "=?"


def _clean_subject_once(value):
    # Every line break is a control (CR, LF, VT, FF, NEL, ...) or a line/
    # paragraph separator (Zl, Zp): all removed, so no header can be added.
    kept = "".join(ch for ch in value if not unicodedata.category(ch).startswith(("C", "Zl", "Zp")))
    # NFC after the removal: a removed character (e.g. U+200B) between a
    # base and a combining mark must not leave them uncomposed.
    return " ".join(unicodedata.normalize("NFC", kept).split())


def clean_new_subject(value):
    """Control/format and line-break characters removed, NFC, whitespace
    collapsed -- repeated until stable, so `clean(clean(x)) == clean(x)`
    (a stored subject re-checked at execution never drifts). The caller
    decides what an over-long result means (`channel_send` refuses it;
    `send_new` bounds it again)."""
    if not isinstance(value, str):
        return ""
    for _ in range(4):
        cleaned = _clean_subject_once(value)
        if cleaned == value:
            break
        value = cleaned
    return value

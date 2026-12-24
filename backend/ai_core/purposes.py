"""Which purposes may a provider row serve? (Phase 23 D13, ADR-023).

`ModelProvider.allowed_purposes` limits a row to the listed purposes; empty
means every purpose, as before the field existed. `serves()` is the one rule:
`InferenceGateway._eligible_providers` applies it to every call before any
ordering, so a row is neither primary nor fallback for a purpose it does not
list. A malformed stored list serves nothing.

`chat` is never listed: a row that answers chat has no limit.

The Mac's own model (`apple-local`, the helper in `node/friday-model`) is
stricter: only `APPLE_LOCAL_PURPOSES`, whatever its row says, and an empty list
means nothing. A purpose joins that set in a reviewed change, together with the
ADR-023 amendment that holds its measurement.

Pure: no database access, no business import (ADR-002).
"""

import re

CHAT = "chat"
MAX_PURPOSES = 50
MAX_PURPOSE_CHARS = 50  # `ModelUsage.purpose`
_PURPOSE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*")

APPLE_LOCAL_NAME = "apple-local"
APPLE_LOCAL_KEY_ENV = "APPLE_LOCAL_API_KEY"
# Measured 2026-12-24 (ADR-023): no product purpose qualifies. The owner's own
# pinned check (`manage.py preflight`) is all that is left.
APPLE_LOCAL_PURPOSES = frozenset({"ops.preflight"})


def list_error(value):
    """Why `value` is not a valid `allowed_purposes` list ("" = valid)."""
    if not isinstance(value, list):
        return "must be a list of purposes"
    if len(value) > MAX_PURPOSES:
        return f"at most {MAX_PURPOSES} purposes"
    for purpose in value:
        if (
            not isinstance(purpose, str)
            or len(purpose) > MAX_PURPOSE_CHARS
            or not _PURPOSE.fullmatch(purpose)
        ):
            return "each purpose must look like memory.extraction"
    if len(set(value)) != len(value):
        return "duplicate purposes"
    if CHAT in value:
        return "chat is never listed (a row that answers chat has no limit)"
    return ""


def is_apple_local(provider):
    """Is this the Mac's own model? By name or by the key only its helper
    knows, so a renamed or second row for it is no way around the rule."""
    names = [getattr(provider, "api_key_env_var", "")]
    extra = getattr(provider, "api_key_env_vars", None)
    names += extra if isinstance(extra, list) else []
    return getattr(provider, "name", "") == APPLE_LOCAL_NAME or APPLE_LOCAL_KEY_ENV in names


def serves(provider, purpose):
    """May this row serve `purpose`?"""
    allowed = getattr(provider, "allowed_purposes", [])
    if is_apple_local(provider):
        return not list_error(allowed) and purpose in allowed and purpose in APPLE_LOCAL_PURPOSES
    if allowed == []:
        return True
    return not list_error(allowed) and purpose in allowed

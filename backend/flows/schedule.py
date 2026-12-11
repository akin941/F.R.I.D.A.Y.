"""Schedule and webhook triggers (Phase 14 branch 3, ADR-019 decisions 5, 10).

Two schedule shapes, no cron dependency:
- `{"kind": "schedule", "every_minutes": 5..1440}`
- `{"kind": "schedule", "at": "HH:MM", "weekdays": [0..6]}` (0 = Monday,
  local `TIME_ZONE`; `weekdays` defaults to every day)

`next_occurrence(trigger, after)` returns the first moment strictly after
`after`. Missed runs are never caught up: the beat advances `next_run_at`
to the next future occurrence before it starts a run.

Webhooks: `sign(secret, timestamp, body)` = hex HMAC-SHA256 over
`"<timestamp>.<body>"`; the secret is stored Fernet-encrypted with
`FRIDAY_CREDENTIAL_KEY` (never in the database in clear).
"""

import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta

from django.utils import timezone

from core import crypto
from core.crypto import CredentialKeyMissing  # noqa: F401 -- re-exported

logger = logging.getLogger(__name__)
AT_RE = re.compile(r"\A([01][0-9]|2[0-3]):([0-5][0-9])\Z")
MIN_EVERY = 5
MAX_EVERY = 24 * 60


def trigger_problems(trigger: dict) -> list[tuple[str, str]]:
    kind = trigger.get("kind")
    # Phase 20 D4: `{"kind": "error"}` (an error flow) takes no other key.
    if kind in ("manual", "webhook", "error"):
        if set(trigger) - {"kind"}:
            return [("trigger", "unknown_keys")]
        return []
    if kind == "subflow":
        # Phase 21 D2 (ADR-025 decision 1): a callable flow -- runs only as a
        # child of a caller's `subflow` step (or manually, attended).
        from flows.schema import subflow_trigger_problems

        return subflow_trigger_problems(trigger)
    if kind == "event":
        # Phase 20 D3: the shape, the registered kind and its closed
        # conditions; the workspace checks run in `services`.
        from flows.triggers import event_shape_problems

        return event_shape_problems(trigger)
    if kind != "schedule":
        return [("trigger.kind", "unknown_trigger")]
    keys = set(trigger) - {"kind"}
    if keys == {"every_minutes"}:
        every = trigger["every_minutes"]
        if (
            not isinstance(every, int)
            or isinstance(every, bool)
            or not (MIN_EVERY <= every <= MAX_EVERY)
        ):
            return [("trigger.every_minutes", "out_of_range")]
        return []
    if "at" in keys and keys <= {"at", "weekdays"}:
        problems = []
        if not isinstance(trigger["at"], str) or not AT_RE.match(trigger["at"]):
            problems.append(("trigger.at", "bad_time"))
        days = trigger.get("weekdays", list(range(7)))
        if (
            not isinstance(days, list)
            or not days
            or len(set(days)) != len(days)
            or any(not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6 for d in days)
        ):
            problems.append(("trigger.weekdays", "bad_weekdays"))
        return problems
    return [("trigger", "unknown_keys")]


def next_occurrence(trigger: dict, after: datetime) -> datetime | None:
    if trigger.get("kind") != "schedule":
        return None
    if "every_minutes" in trigger:
        return after + timedelta(minutes=trigger["every_minutes"])
    hour, minute = (int(part) for part in trigger["at"].split(":"))
    days = set(trigger.get("weekdays", range(7)))
    local = timezone.localtime(after)
    for offset in range(0, 8):
        day = (local + timedelta(days=offset)).date()
        candidate = timezone.make_aware(
            datetime(day.year, day.month, day.day, hour, minute), local.tzinfo
        )
        if candidate > after and candidate.weekday() in days:
            return candidate
    return None


# --- webhook secrets ---


def new_secret() -> tuple[str, str]:
    """(clear secret shown once, encrypted value stored) -- `core.crypto`
    (Phase 15 D2: one key, rotatable with FRIDAY_CREDENTIAL_KEY_PREVIOUS)."""
    secret = secrets.token_urlsafe(32)
    return secret, crypto.encrypt(secret)


def decrypt_secret(encrypted: str) -> str | None:
    if not encrypted:
        return None
    try:
        return crypto.decrypt(encrypted)
    except (crypto.Undecryptable, crypto.CredentialKeyMissing):
        # A changed or missing FRIDAY_CREDENTIAL_KEY: the owner re-issues the
        # secret. Logged without the value.
        logger.warning("flows: a stored webhook secret is unreadable (credential key changed?)")
        return None


def sign(secret: str, timestamp: str, body: bytes) -> str:
    message = timestamp.encode() + b"." + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify(secret: str, timestamp: str, body: bytes, signature: str) -> bool:
    """Constant-time, on bytes: a non-ASCII header (latin-1 from WSGI) is a
    mismatch, never an exception."""
    provided = (signature or "").encode("utf-8", "replace")
    return hmac.compare_digest(sign(secret, timestamp, body).encode(), provided)

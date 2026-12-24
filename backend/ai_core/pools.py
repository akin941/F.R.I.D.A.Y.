"""Provider key pools (Phase 19 branch 3, ADR-023 decision 6).

A provider row may carry a small pool of the owner's OWN keys for that
provider: slot 0 is the row's existing `api_key_env_var`; slots 1..7 are the
env var NAMES in `ModelProvider.api_key_env_vars` (at most `MAX_POOL_SLOTS`
names in all). Only names live in the database; every value stays in env and
is read at request time by `BaseAdapter._api_key` -- never written to the
database, the vault, a log, an audit row, an exception or a `ModelUsage` row
(rows carry only the slot INDEX, `context_report["key_slot"]`).

The name rule (`name_error`) keeps the gateway from ever being pointed at an
unrelated secret and sending it to a provider: a pool name must match
`NAME_PATTERN` (suffix `_API_KEY` / `_KEY`, optionally `_<n>`) and must not
start with a denied prefix (`DENIED_PREFIXES`). It is enforced by
`manage.py set_provider_key_pool`, re-checked at every call (a pool name that
fails it -- e.g. edited into the database by hand -- is never read) and by
preflight `provider_pools`. Slot 0 is the row's long-standing key name and is
read as before (no rule applied at call time: no behaviour change without a
pool).

Rotation (the gateway's attempt loop, `InferenceGateway._attempt_loop`):
selection is sticky -- the first slot whose env var is set and that is not
cooling down. On a 429 (`rate_limit`) the attempt row is written, that slot
cools down for the provider's `Retry-After` (capped at
`RETRY_AFTER_CAP_SECONDS`, default `DEFAULT_RATE_LIMIT_SECONDS`) and the next
slot is tried at once, without the retry backoff sleep; with every slot
cooling the call moves to the next provider. An `auth_error` cools that one
slot for `AUTH_ERROR_COOLDOWN_SECONDS` (one revoked key does not kill the
pool; preflight surfaces it). Every other error keeps the retry/backoff rule
on the same slot. A row WITHOUT a pool (the default: pool size 1) behaves
exactly as before -- a 429 retries the one key with backoff.

Slot cooldowns live in the Django cache (no DB write). Without Redis the
cache is LocMem, so they are per process (web and worker each keep their
own); preflight `provider_pools` WARNs. A cache outage never fails a call:
the cooldown is advisory.

No business import (ADR-002); no model import (the adapters import this).
"""

import logging
import os
import re

from django.core.cache import cache

logger = logging.getLogger(__name__)

MAX_POOL_SLOTS = 8
NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,90}_(API_KEY|KEY)(_[0-9]{1,2})?$")
# The brief's denylist (D6) plus install secrets that also match the suffix
# rule (`NODE_SIGNING_KEY`, `MINIO_*_KEY`, every `FRIDAY_*` name --
# `FRIDAY_CREDENTIAL_KEY` included) and (branch 3 review) the harness's own
# credentials (`CODEX_API_KEY`, `HARNESS_*`): keys that belong to an
# external CLI, never to a provider row. `VOICE_` is deliberately NOT denied:
# `VOICE_API_KEY` is itself a provider row's slot-0 name (the local speech
# server's placeholder), so its pool names (`VOICE_API_KEY_2`) stay valid.
DENIED_PREFIXES = (
    "DJANGO_",
    "DATABASE_",
    "POSTGRES_",
    "REDIS_",
    "CELERY_",
    "SECRET_",
    "FRIDAY_CREDENTIAL_KEY",
    "AWS_",
    "GITHUB_",
    "SSH_",
    "AGE_",
    "FRIDAY_",
    "NODE_SIGNING_",
    "MINIO_",
    "CODEX_",
    "HARNESS_",
)

DEFAULT_RATE_LIMIT_SECONDS = 60
RETRY_AFTER_CAP_SECONDS = 300
AUTH_ERROR_COOLDOWN_SECONDS = 3600

RATE_LIMIT = "rate_limit"
AUTH_ERROR = "auth_error"
# The error types a POOLED row answers by rotating to its next slot.
ROTATING_ERRORS = frozenset({RATE_LIMIT, AUTH_ERROR})

_COOLDOWN_KEY = "ai_core:key_slot_cooldown:{pk}:{slot}:{name}"


def name_error(name):
    """Why `name` may not be a pool slot's env var name ("" = it may)."""
    if not isinstance(name, str) or not name:
        return "empty name"
    # fullmatch, not match: `$` also matches before a trailing newline, so
    # `match` would accept "OPENAI_API_KEY\n" (an env var that can never be
    # the one named).
    if not NAME_PATTERN.fullmatch(name):
        return "must match [A-Z][A-Z0-9_]*_(API_KEY|KEY)(_<n>)?"
    for prefix in DENIED_PREFIXES:
        if name.startswith(prefix):
            return f"denied prefix {prefix}"
    return ""


def pool_errors(slot0, names):
    """Problems with a whole pool (slot 0's name + the extra `names`), for
    the command and preflight: each name's rule, duplicates, the size cap."""
    errors = []
    if not isinstance(names, list | tuple):
        return ["api_key_env_vars must be a list of env var names"]
    if len(names) + 1 > MAX_POOL_SLOTS:
        errors.append(f"{len(names) + 1} slots (at most {MAX_POOL_SLOTS}, slot 0 included)")
    seen = {slot0} if slot0 else set()
    for name in names:
        problem = name_error(name)
        if problem:
            errors.append(f"{name!r}: {problem}")
        elif name in seen:
            errors.append(f"{name}: duplicate slot")
        seen.add(name)
    return errors


def extra_names(provider):
    """The row's configured extra slot names (raw; may fail the rule)."""
    names = getattr(provider, "api_key_env_vars", None) or []
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def is_pool(provider):
    """True when the row has a pool (more than its one slot-0 key)."""
    return bool(extra_names(provider))


def slot_names(provider):
    """`[(slot, env var name)]` the gateway may read for this row: slot 0
    (the row's `api_key_env_var`, read as before) and every extra name that
    passes the rule -- at most `MAX_POOL_SLOTS` slots, duplicates dropped.
    Slot numbers are positions in the configured pool, so a refused name
    leaves a gap rather than shifting the others."""
    slots = [(0, getattr(provider, "api_key_env_var", "") or "")]
    seen = {slots[0][1]}
    for index, name in enumerate(extra_names(provider)[: MAX_POOL_SLOTS - 1], start=1):
        if name_error(name) or name in seen:
            continue
        seen.add(name)
        slots.append((index, name))
    return slots


def slot_env_name(provider, slot):
    """The env var NAME of `slot` ("" when the row has no such usable slot)."""
    for index, name in slot_names(provider):
        if index == slot:
            return name
    return ""


def slot_is_set(name):
    return bool(name) and bool(os.environ.get(name, ""))


def set_slots(provider):
    """The slot indices whose env var is set, in slot order."""
    return [index for index, name in slot_names(provider) if slot_is_set(name)]


def has_key(provider):
    """D6 eligibility: a row is keyed when ANY slot's env var is set."""
    return bool(set_slots(provider))


def _key(provider, slot):
    return _COOLDOWN_KEY.format(pk=provider.pk, slot=slot, name=slot_env_name(provider, slot))


def cooling_slots(provider):
    """`{slot: reason}` of this row's slots cooling down right now."""
    slots = [index for index, _ in slot_names(provider)]
    keys = {_key(provider, slot): slot for slot in slots}
    try:
        found = cache.get_many(list(keys))
    except Exception:  # noqa: BLE001 -- advisory: a cache outage cools nothing
        logger.warning("ai_core: could not read key-slot cooldowns from the cache")
        return {}
    return {keys[key]: str(value) for key, value in found.items()}


def pick_slot(provider, *, exclude=()):
    """Sticky selection: the first slot whose env var is set, not cooling
    down and not in `exclude`; None when there is none. A row without a pool
    always gets slot 0 (as before: its one key, cooldowns never apply)."""
    if not is_pool(provider):
        return 0 if 0 not in exclude else None
    cooling = cooling_slots(provider)
    for slot in set_slots(provider):
        if slot not in exclude and slot not in cooling:
            return slot
    return None


def cooldown_seconds(error_type, retry_after=None):
    """How long a pooled slot cools after `error_type`: `Retry-After`
    (capped at `RETRY_AFTER_CAP_SECONDS`) or `DEFAULT_RATE_LIMIT_SECONDS`
    for a 429; `AUTH_ERROR_COOLDOWN_SECONDS` for an auth error."""
    if error_type == AUTH_ERROR:
        return AUTH_ERROR_COOLDOWN_SECONDS
    if retry_after is None or retry_after <= 0:
        return DEFAULT_RATE_LIMIT_SECONDS
    return max(1, min(int(-(-retry_after // 1)), RETRY_AFTER_CAP_SECONDS))


def cool_slot(provider, slot, error_type, retry_after=None):
    """Cool one slot (cache only, best effort). Returns the seconds used."""
    seconds = cooldown_seconds(error_type, retry_after)
    try:
        cache.set(_key(provider, slot), error_type, timeout=seconds)
    except Exception:  # noqa: BLE001 -- advisory
        logger.warning("ai_core: could not record a key-slot cooldown in the cache")
    return seconds

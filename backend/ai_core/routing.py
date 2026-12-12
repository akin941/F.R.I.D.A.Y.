"""Provider routing helpers (Phase 19, ADR-023).

Branch 1a: the locality rule. Branch 2 (D5/D6): chain/hint configuration
(`chain_for`, `hint_for`, `validate_config`), hint ordering keys, the
per-provider cooldown (circuit breaker) kept in the Django cache, and the
L2/L3 never-to-cloud filters. The gateway (`InferenceGateway.
_select_providers`) is the one caller that applies them to a call. `effective_locality()` is the ONE
implementation of "does a call to this row stay on this Mac?" -- used by
normal selection, `only_provider` pins (preflight included), the seed,
`manage.py set_provider_locality`, preflight and the HUD. The only other
copy is the FROZEN one inside migration `0020` (migrations never import app
code); `ai_core/tests/test_locality.py` pins it against this one.

The rule (D3): a `fake` row (no network at all) is local; any other row is
local only when it is declared local AND its `base_url` host is loopback --
`127.0.0.0/8`, `::1`, `localhost` -- or `host.docker.internal` (the Mac
itself, seen from a Compose container). Everything else is cloud:
an empty `base_url` (it means the vendor's own cloud endpoint), any LAN
address, and `.local` mDNS names (any host on the network can answer one).
Because `base_url` stays admin-editable, the rule is re-checked on every
call: a row declared local whose host was edited to a cloud host counts as
cloud from the next call on.

The locality rule is pure. The cooldown reads/writes the Django cache only
(no DB write: with LocMem -- no Redis -- it is per process, documented and
WARNed by preflight `routing_chains`); `latency_p50` reads `ModelUsage`.
No business import (ADR-002 / import-linter).
"""

import ipaddress
import logging
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

LOCAL = "local"
CLOUD = "cloud"

# Exact host names (lower case) that always mean "this machine".
_LOCAL_HOST_NAMES = frozenset({"localhost", "host.docker.internal"})
_FAKE_PROVIDER_TYPE = "fake"


def _host_of(base_url):
    try:
        return (urlsplit(str(base_url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def host_is_local(base_url):
    """True when `base_url`'s host passes the loopback rule. An empty or
    unparsable URL is not local."""
    host = _host_of(base_url)
    if not host:
        return False
    if host in _LOCAL_HOST_NAMES:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_loopback


def effective_locality(provider, *, declared=None):
    """`"local"` or `"cloud"` for this row right now.

    A `fake` row is always local: its adapter is in-process and makes no
    network request at all. Otherwise `declared` defaults to the row's
    stored `locality`; the seed and `set_provider_locality --local` pass
    `declared="local"` to ask "would this row qualify as local?" -- the
    same rule, not a copy of it. A row declared cloud is always cloud (the
    owner may keep a loopback proxy that forwards to a vendor, and mark it
    cloud)."""
    if getattr(provider, "provider_type", "") == _FAKE_PROVIDER_TYPE:
        return LOCAL
    if declared is None:
        declared = getattr(provider, "locality", CLOUD) or CLOUD
    if declared != LOCAL:
        return CLOUD
    return LOCAL if host_is_local(getattr(provider, "base_url", "")) else CLOUD


def is_local(provider):
    return effective_locality(provider) == LOCAL


# --- chains and hints (D6) ---------------------------------------------------

HINT_KINDS = ("cost", "latency", "quality")
DEFAULT_MAX_CHAIN = 4
# `quality` hint: strong > mid > cheap tier membership (lower rank first).
QUALITY_RANK = {"strong": 0, "mid": 1, "cheap": 2}
LATENCY_WINDOW = timedelta(hours=24)
LATENCY_MIN_SAMPLES = 5


def max_chain():
    return int(getattr(settings, "AI_ROUTING_MAX_CHAIN", DEFAULT_MAX_CHAIN) or DEFAULT_MAX_CHAIN)


def validate_config(chains, hints, *, limit=None):
    """Structural errors in `AI_ROUTING_CHAINS` / `AI_ROUTING_HINTS` (a list
    of strings; empty = valid). Database facts (does each name exist with the
    purpose's capability?) are preflight `routing_chains`' job."""
    limit = limit or max_chain()
    errors = []
    if not isinstance(chains, dict):
        errors.append("AI_ROUTING_CHAINS must be an object {purpose: [provider, ...]}")
        chains = {}
    if not isinstance(hints, dict):
        errors.append("AI_ROUTING_HINTS must be an object {purpose: kind}")
        hints = {}
    for purpose, names in chains.items():
        if not isinstance(purpose, str) or not purpose:
            errors.append(f"chain purpose {purpose!r} is not a non-empty string")
            continue
        if not isinstance(names, list) or not names:
            errors.append(f"chain {purpose}: must be a non-empty list of provider names")
            continue
        if not all(isinstance(name, str) and name for name in names):
            errors.append(f"chain {purpose}: every entry must be a provider name")
            continue
        if len(names) > limit:
            errors.append(f"chain {purpose}: {len(names)} entries (at most {limit})")
        if len(set(names)) != len(names):
            errors.append(f"chain {purpose}: duplicate provider names")
    for purpose, kind in hints.items():
        if kind not in HINT_KINDS:
            errors.append(f"hint {purpose}: {kind!r} is not one of {', '.join(HINT_KINDS)}")
    return errors


def chain_for(purpose):
    """The configured chain of `purpose` (provider names, in order), or [].
    A malformed entry is ignored here (startup validation refuses it); at
    most `AI_ROUTING_MAX_CHAIN` names, duplicates dropped."""
    names = (getattr(settings, "AI_ROUTING_CHAINS", None) or {}).get(purpose)
    if not isinstance(names, list):
        return []
    chain = []
    for name in names:
        if isinstance(name, str) and name and name not in chain:
            chain.append(name)
    return chain[: max_chain()]


def hint_for(purpose):
    """The routing hint of `purpose` (`cost`/`latency`/`quality`) or ""."""
    kind = (getattr(settings, "AI_ROUTING_HINTS", None) or {}).get(purpose, "")
    return kind if kind in HINT_KINDS else ""


def local_only_purpose(purpose):
    """L3: is `purpose` listed in `AI_LOCAL_ONLY_PURPOSES`?"""
    return purpose in (getattr(settings, "AI_LOCAL_ONLY_PURPOSES", None) or ())


def drop_cloud_after_local(candidates):
    """L2 (D5): when the first candidate is (effectively) local, every later
    candidate must be local too. Returns `(kept, dropped)`; the caller
    applies it to personal-data calls only."""
    if not candidates or _locality(candidates[0]) != LOCAL:
        return list(candidates), []
    kept = [candidates[0]]
    dropped = []
    for provider in candidates[1:]:
        (kept if _locality(provider) == LOCAL else dropped).append(provider)
    return kept, dropped


def _locality(provider):
    return getattr(provider, "_effective_locality", None) or effective_locality(provider)


def latency_p50(provider_ids, *, now=None):
    """{provider_id: p50 latency_ms} over successful attempt rows of the last
    24 h, for providers with at least `LATENCY_MIN_SAMPLES` rows."""
    from django.db.models import Aggregate, Count, FloatField
    from django.utils import timezone

    from ai_core.models import ModelUsage

    class _Median(Aggregate):
        function = "percentile_cont"
        template = "percentile_cont(0.5) WITHIN GROUP (ORDER BY %(expressions)s)"
        output_field = FloatField()

    if not provider_ids:
        return {}
    since = (now or timezone.now()) - LATENCY_WINDOW
    rows = (
        ModelUsage.objects.filter(
            provider_id__in=list(provider_ids), success=True, created_at__gte=since
        )
        .values("provider_id")
        .annotate(samples=Count("id"), p50=_Median("latency_ms"))
    )
    return {row["provider_id"]: row["p50"] for row in rows if row["samples"] >= LATENCY_MIN_SAMPLES}


# --- cooldown / circuit breaker (D6) ----------------------------------------

_FAILURES_KEY = "ai_core:provider_failures:{}"
_COOLDOWN_KEY = "ai_core:provider_cooldown:{}"


def _threshold():
    return max(1, int(getattr(settings, "AI_PROVIDER_FAILURE_THRESHOLD", 3) or 3))


def _cooldown_seconds():
    return max(1, int(getattr(settings, "AI_PROVIDER_COOLDOWN_SECONDS", 60) or 60))


def note_failure(provider):
    """One more consecutive RETRYABLE failure of `provider`; at the
    threshold the provider cools down for `AI_PROVIDER_COOLDOWN_SECONDS`
    and the count restarts. Cache only, best effort (a cache outage never
    fails a call)."""
    key = _FAILURES_KEY.format(provider.pk)
    try:
        cache.add(key, 0, timeout=_cooldown_seconds() * 10)
        count = cache.incr(key)
        if count >= _threshold():
            cache.set(_COOLDOWN_KEY.format(provider.pk), 1, timeout=_cooldown_seconds())
            cache.delete(key)
    except Exception:  # noqa: BLE001 -- the breaker is advisory
        logger.warning("ai_core: could not record a provider failure in the cache")


def note_success(provider):
    """A served attempt ends the provider's run of consecutive failures."""
    try:
        cache.delete(_FAILURES_KEY.format(provider.pk))
    except Exception:  # noqa: BLE001 -- the breaker is advisory
        logger.warning("ai_core: could not reset a provider failure count in the cache")


def cooling_ids(provider_ids):
    """The subset of `provider_ids` currently cooling down."""
    ids = list(provider_ids)
    if not ids:
        return set()
    keys = {_COOLDOWN_KEY.format(pk): pk for pk in ids}
    try:
        found = cache.get_many(list(keys))
    except Exception:  # noqa: BLE001 -- the breaker is advisory: no cooldown
        logger.warning("ai_core: could not read provider cooldowns from the cache")
        return set()
    return {keys[key] for key in found}


def cache_is_per_process():
    """True when the default cache is LocMem: cooldowns are then per
    process (web and worker each keep their own)."""
    backend = (getattr(settings, "CACHES", {}) or {}).get("default", {}).get("BACKEND", "")
    return backend.endswith("LocMemCache")

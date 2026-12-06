"""Provider routing helpers (Phase 19, ADR-023).

Branch 1a holds only the locality rule. `effective_locality()` is the ONE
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

Pure: no database, no cache, no business import (ADR-002 / import-linter).
"""

import ipaddress
from urllib.parse import urlsplit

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

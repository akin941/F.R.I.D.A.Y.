"""The base URL of a local sidecar Friday dials (Phase 17 D2, the Signal D5
rule): plain `http://` on loopback or the sidecar's own compose service
name, nothing else -- no other host, no userinfo, no path, query or
fragment. A sidecar reached over an `internal: true` compose network has
no TLS and needs none; any other host would be a way to send what Friday
asks the sidecar (a search query) somewhere the owner did not choose.

Stdlib only -- no Django import -- so settings (which refuse a bad value at
boot) and the connector bridge (which re-checks it at call time) share it.
"""

import ipaddress
from urllib.parse import urlsplit

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


class SidecarUrlRefused(ValueError):
    """The URL is not an allowed sidecar URL; the message is a fixed
    reason, never the value (it may carry credentials)."""


def sidecar_base_url(value, *, service, default_port):
    """`http://<host>:<port>` for `value`, or `SidecarUrlRefused`.
    `service` is the one compose host name allowed besides loopback."""
    if not isinstance(value, str) or not value.strip():
        raise SidecarUrlRefused("empty")
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        raise SidecarUrlRefused("malformed") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "http":
        raise SidecarUrlRefused("scheme")
    if host not in LOOPBACK_HOSTS | {service}:
        raise SidecarUrlRefused("host")
    if parts.username is not None or parts.password is not None:
        raise SidecarUrlRefused("userinfo")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise SidecarUrlRefused("path")
    if ":" in host:
        host = f"[{ipaddress.ip_address(host)}]"
    return f"http://{host}:{port or default_port}"

"""The SSRF guard of the HTTP connector executor (Phase 15 D3).

`resolve_public(host)` -> a validated global IP address for `host` or
`GuardRefused(code)`. Rules: a DNS name only (no IP literal, no userinfo,
no port in the name), every resolved address global after unwrapping
IPv4-mapped (::ffff:0:0/96), NAT64 (64:ff9b::/96), 6to4 (2002::/16) and
Teredo (2001::/32); the caller then connects to that IP literal with the
original `Host` header and TLS SNI/verification against the hostname, so
a DNS answer that changes between check and connect (rebinding) is never
used. Pure: standard library only.
"""

import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

_HOST_RE = re.compile(r"\A(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class GuardRefused(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _embedded_v4(address):
    if address.version != 6:
        return None
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address in _NAT64:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    return None


def is_public(address) -> bool:
    address = ipaddress.ip_address(address)
    if not address.is_global or address.is_multicast:
        return False
    embedded = _embedded_v4(address)
    if embedded is not None and (not embedded.is_global or embedded.is_multicast):
        return False
    return True


def check_host(host: str) -> str:
    """A lowercase DNS name, or `GuardRefused("bad_host")`."""
    if not isinstance(host, str):
        raise GuardRefused("bad_host")
    host = host.strip().lower().rstrip(".")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise GuardRefused("ip_literal")
    if not _HOST_RE.match(host):
        raise GuardRefused("bad_host")
    return host


DNS_TIMEOUT_SECONDS = 5.0


def resolve_public(host: str, *, resolver=socket.getaddrinfo, timeout=DNS_TIMEOUT_SECONDS) -> str:
    """`getaddrinfo` has no timeout of its own: it runs in a worker thread
    bounded by `timeout` (a stalled resolver fails `dns_failed`)."""
    host = check_host(host)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        infos = pool.submit(resolver, host, 443, type=socket.SOCK_STREAM).result(timeout=timeout)
    except (OSError, FutureTimeout):
        raise GuardRefused("dns_failed") from None
    finally:
        pool.shutdown(wait=False)
    addresses = []
    for info in infos:
        raw = info[4][0].split("%", 1)[0]
        try:
            addresses.append(ipaddress.ip_address(raw))
        except ValueError:
            raise GuardRefused("dns_failed") from None
    if not addresses:
        raise GuardRefused("dns_failed")
    # Every answer must be public: one private record refuses the host.
    if not all(is_public(a) for a in addresses):
        raise GuardRefused("private_address")
    return str(addresses[0])

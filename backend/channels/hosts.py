"""Public-host checks for the email channel's IMAP and SMTP servers
(Phase 16 D6, review fix 1).

The owner types the hosts, and the adapter sends the vault's passwords to
them: a private, loopback or link-local host would turn the channel into
an SSRF probe that hands those passwords to whatever listens there. So:

- at `PATCH` time (`check_public_host`) a host must be a DNS name (no IP
  literal) whose every address is public;
- at connect time (`public_address`) the name is resolved again and the
  adapter dials that **pinned** address, with TLS SNI and certificate
  verification still on the original name -- a DNS answer that changes
  between check and connect (rebinding) is never used.

Both reuse the HTTP connector executor's guard (`connectors.http_guard`,
standard library only). Under `CHANNELS_BLOCK_NETWORK` the default
resolver refuses (tests install a fake one): no test reaches DNS.
"""

import socket

from channels.adapters.base import ChannelError
from channels.adapters.network import network_blocked
from connectors.http_guard import GuardRefused, resolve_public


def _blocked_resolver(*args, **kwargs):
    raise OSError("network blocked")


# Tests replace this; `None` means the system resolver (or the refusing one
# under CHANNELS_BLOCK_NETWORK).
resolver = None


def _resolver():
    if resolver is not None:
        return resolver
    return _blocked_resolver if network_blocked() else socket.getaddrinfo


class HostRefused(ValueError):
    """A closed code: `ip_literal`, `bad_host`, `dns_failed`,
    `private_address`."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def check_public_host(host):
    """Raise `HostRefused` unless `host` is a DNS name resolving only to
    public addresses."""
    try:
        resolve_public(host, resolver=_resolver())
    except GuardRefused as exc:
        raise HostRefused(exc.code) from None


def public_address(host):
    """The pinned public address to dial for `host`, or `ChannelError`
    with the guard's closed code."""
    try:
        return resolve_public(host, resolver=_resolver())
    except GuardRefused as exc:
        raise ChannelError(exc.code) from None

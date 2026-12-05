"""Channel adapters (Phase 16 D1): the interface and the per-kind registry.

An adapter only dials out: it receives (long poll, websocket, local daemon,
IMAP), normalises each message to an `Envelope` and hands it to
`channels.ingest.accept_envelope` -- it never runs the LLM inline -- and it
sends a reply text to one peer's immutable id. A pollable adapter
(`pollable = True`) also offers `poll_once(account)` for `manage.py
run_channels`; a streaming adapter (`streaming = True`) offers
`run_session(account, session)`, one websocket connection run in a session
thread (`channels.runner`). The real adapters register at startup
(`ChannelsConfig.ready`): Telegram since D3 (`channels.adapters.telegram`),
Discord and Slack since D4 (`channels.adapters.discord`, `.slack`), email
since D6 (`channels.adapters.mail`, IMAP polled every 2 minutes); tests
swap in `FakeAdapter`.
"""

from channels.adapters.base import ChannelAdapter, ChannelError, SendFailed

_ADAPTERS: dict[str, ChannelAdapter] = {}


def register_adapter(adapter: ChannelAdapter) -> None:
    if adapter.kind in _ADAPTERS:
        raise ValueError(f"an adapter for {adapter.kind!r} is already registered.")
    _ADAPTERS[adapter.kind] = adapter


def unregister_adapter(kind: str) -> None:
    """Test-only; production adapters register once at startup."""
    _ADAPTERS.pop(kind, None)


def get_adapter(kind: str) -> ChannelAdapter | None:
    return _ADAPTERS.get(kind)


__all__ = [
    "ChannelAdapter",
    "ChannelError",
    "SendFailed",
    "get_adapter",
    "register_adapter",
    "unregister_adapter",
]

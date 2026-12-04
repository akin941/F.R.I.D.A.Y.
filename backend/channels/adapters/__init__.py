"""Channel adapters (Phase 16 D1): the interface and the per-kind registry.

An adapter only dials out: it receives (long poll, websocket, local daemon,
IMAP), normalises each message to an `Envelope` and hands it to
`channels.ingest.accept_envelope` -- it never runs the LLM inline -- and it
sends a reply text to one peer's immutable id. Branch 1 ships the interface
and `FakeAdapter`; the real adapters register themselves in later branches
(D3-D6).
"""

from channels.adapters.base import ChannelAdapter, SendFailed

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


__all__ = ["ChannelAdapter", "SendFailed", "get_adapter", "register_adapter", "unregister_adapter"]

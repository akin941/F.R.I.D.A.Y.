"""Chat commands handled before a turn (Phase 16 D2/D3).

A command is a message starting with a registered word (Telegram's
`/link <code>`). The pipeline runs it instead of a turn and before
pairing, so an unknown sender holding a web-minted link code is paired by
it. Handlers are registered by the app that owns the command's data --
`integrations` registers `/link` at startup (it owns `TelegramLinkCode`) --
so `channels` never imports `integrations` (import-linter).

A handler is `handler(account, *, external_id, display, argument) ->
(succeeded, reply)`: it returns whether the command worked and the reply
text (sent to `external_id` only), and never raises for a bad argument.
The pipeline sends a failure reply only where a sender may be answered at
all (not on a `silent` account, not to a revoked or ineligible peer).
"""

_HANDLERS = {}  # (kind, word) -> handler


def register_command(kind, word, handler):
    key = (kind, word)
    if key in _HANDLERS and _HANDLERS[key] is not handler:
        raise ValueError(f"a handler for {word!r} on {kind!r} is already registered.")
    _HANDLERS[key] = handler


def unregister_command(kind, word):
    """Test-only."""
    _HANDLERS.pop((kind, word), None)


def match(kind, text):
    """`(handler, argument)` when `text` is a registered command on `kind`,
    else None. `/link CODE` and `/link` both match `/link`."""
    head, _, rest = (text or "").strip().partition(" ")
    handler = _HANDLERS.get((kind, head))
    if handler is None:
        return None
    return handler, rest.strip()

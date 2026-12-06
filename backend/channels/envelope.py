"""The one shape every adapter normalises an inbound message to (D1)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Envelope:
    """`external_id` is the sender's immutable provider id (see
    `ChannelPeer.external_id`); `message_id` the provider's id of this
    message (the dedupe key); `is_direct` False for anything that is not a
    one-to-one message (dropped by the pipeline). `display` is an optional
    sender label for the owner's pairing list -- truncated and scrubbed
    before it is stored, never trusted."""

    external_id: str
    text: str
    message_id: str
    is_direct: bool
    subject: str | None = None
    display: str = ""

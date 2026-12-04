"""The adapter interface (Phase 16 D1)."""

from abc import ABC, abstractmethod


class SendFailed(Exception):  # noqa: N818 -- a closed outcome, not an error type name
    """A send did not go out. `code` is a closed token (`auth_failed`,
    `timeout`, `refused`, ...), never provider text."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class ChannelAdapter(ABC):
    """One per kind. `send` delivers `text` to exactly `external_id` on
    `account` (a reply to that peer's own turn, ADR-020) and chunks it to
    the provider's limit itself. It raises `SendFailed` and never logs the
    text or the id."""

    kind: str = ""

    @abstractmethod
    def send(self, account, external_id: str, text: str) -> None: ...

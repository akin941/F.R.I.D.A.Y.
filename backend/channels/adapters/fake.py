"""An in-memory adapter for tests (Phase 16 branch 1): records every send
instead of reaching a provider. Never registered outside tests."""

from channels.adapters.base import ChannelAdapter, SendFailed


class FakeAdapter(ChannelAdapter):
    def __init__(self, kind, *, fail_with=None):
        self.kind = kind
        self.fail_with = fail_with
        self.sent = []

    def send(self, account, external_id, text):
        if self.fail_with:
            raise SendFailed(self.fail_with)
        self.sent.append((account.pk, external_id, text))

    def texts_to(self, external_id):
        return [text for _, peer, text in self.sent if peer == external_id]

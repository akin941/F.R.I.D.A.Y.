"""`channel_discord` -- a vault-only stub for the Discord channel (Phase 16 D1, N2).

Not a connector: it exists only so the credential vault
(`connectors.credentials.known_connectors`) accepts the Discord channel's
secrets. Status `stub`: no tools, no read channels, no binding, no row on
`/connectors`. The `channels` app reads the secret with
`credential_value(workspace, "channel_discord", <name>)` inside its adapter
(ADR-020). Credentials: the bot token of the owner's Discord application
(gateway intents `DIRECT_MESSAGES`, `MESSAGE_CONTENT`).
"""

from connectors.manifest import (
    KIND_NATIVE,
    STATUS_STUB,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
)

# The vault names this channel's adapter reads (documentation; the
# `channels` app keeps its own copy for the `channels_accounts` preflight row).
CREDENTIAL_NAMES = ("bot_token",)

MANIFEST = ConnectorManifest(
    name="channel_discord",
    version=1,
    display_name="Discord kanalı",
    kind=KIND_NATIVE,
    status=STATUS_STUB,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset(),
    tools=(),
)

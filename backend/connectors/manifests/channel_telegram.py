"""`channel_telegram` -- a vault-only stub for the Telegram channel (Phase 16 D1, N2).

Not a connector: it exists only so the credential vault
(`connectors.credentials.known_connectors`) accepts the Telegram channel's
secrets. Status `stub`: no tools, no read channels, no binding, no row on
`/connectors`. The `channels` app reads the secret with
`credential_value(workspace, "channel_telegram", <name>)` inside its adapter
(ADR-020). Credentials: the Bot API token from @BotFather. Telegram reads
the vault first and falls back to the `TELEGRAM_BOT_TOKEN` env var.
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
    name="channel_telegram",
    version=1,
    display_name="Telegram kanalı",
    kind=KIND_NATIVE,
    status=STATUS_STUB,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset(),
    tools=(),
)

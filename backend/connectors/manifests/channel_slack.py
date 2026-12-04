"""`channel_slack` -- a vault-only stub for the Slack channel (Phase 16 D1, N2).

Not a connector: it exists only so the credential vault
(`connectors.credentials.known_connectors`) accepts the Slack channel's
secrets. Status `stub`: no tools, no read channels, no binding, no row on
`/connectors`. The `channels` app reads the secret with
`credential_value(workspace, "channel_slack", <name>)` inside its adapter
(ADR-020). Credentials: the Socket Mode app-level token (`xapp-...`) and the
bot token (`xoxb-...`).
"""

from connectors.manifest import (
    KIND_NATIVE,
    STATUS_STUB,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
)

# The vault names this channel's adapter reads (documentation; the
# `channels` app keeps its own copy for the `channels_accounts` preflight row).
CREDENTIAL_NAMES = ("app_token", "bot_token")

MANIFEST = ConnectorManifest(
    name="channel_slack",
    version=1,
    display_name="Slack kanalı",
    kind=KIND_NATIVE,
    status=STATUS_STUB,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset(),
    tools=(),
)

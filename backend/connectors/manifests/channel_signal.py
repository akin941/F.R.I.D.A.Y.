"""`channel_signal` -- a vault-only stub for the Signal channel (Phase 16 D1, N2).

Not a connector: it exists only so the credential vault
(`connectors.credentials.known_connectors`) accepts the Signal channel's
secrets. Status `stub`: no tools, no read channels, no binding, no row on
`/connectors`. The `channels` app reads the secret with
`credential_value(workspace, "channel_signal", <name>)` inside its adapter
(ADR-020). Credentials: none: the local `signal-cli` daemon holds the Signal
account; Friday stores no Signal key.
"""

from connectors.manifest import (
    KIND_NATIVE,
    STATUS_STUB,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
)

# The vault names this channel's adapter reads (documentation; the
# `channels` app keeps its own copy for the `channels_accounts` preflight row).
CREDENTIAL_NAMES = ()

MANIFEST = ConnectorManifest(
    name="channel_signal",
    version=1,
    display_name="Signal kanalı",
    kind=KIND_NATIVE,
    status=STATUS_STUB,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset(),
    tools=(),
)

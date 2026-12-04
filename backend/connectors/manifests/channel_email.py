"""`channel_email` -- a vault-only stub for the E-posta channel (Phase 16 D1, N2).

Not a connector: it exists only so the credential vault
(`connectors.credentials.known_connectors`) accepts the E-posta channel's
secrets. Status `stub`: no tools, no read channels, no binding, no row on
`/connectors`. The `channels` app reads the secret with
`credential_value(workspace, "channel_email", <name>)` inside its adapter
(ADR-020; adapter `channels.adapters.mail`, Phase 16 D6). Credentials: the
IMAP and SMTP passwords (host, user, port and folder are
non-secret account state).
"""

from connectors.manifest import (
    KIND_NATIVE,
    STATUS_STUB,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
)

# The vault names this channel's adapter reads (documentation; the
# `channels` app keeps its own copy for the `channels_accounts` preflight row).
CREDENTIAL_NAMES = ("imap_password", "smtp_password")

MANIFEST = ConnectorManifest(
    name="channel_email",
    version=1,
    display_name="E-posta kanalı",
    kind=KIND_NATIVE,
    status=STATUS_STUB,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset(),
    tools=(),
)

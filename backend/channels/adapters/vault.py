"""Vault reads for the Discord and Slack adapters (Phase 16 D1/D4).

`vault_secret(account, name)` decrypts one `channel_<kind>/<name>`
credential of the account's workspace. Failures are closed codes
(`credential_missing`, `credential_unreadable`) raised as `ChannelError`
`from None`, so no value, ciphertext or library text travels with them.
Neither kind has an env fallback (only Telegram does, D1).
"""

from channels.adapters.base import ChannelError
from channels.kinds import VAULT_CONNECTOR


def vault_secret(account, name):
    from connectors.credentials import CredentialUnavailable, credential_value

    try:
        _kind, value = credential_value(account.workspace, VAULT_CONNECTOR[account.kind], name)
    except CredentialUnavailable as exc:
        raise ChannelError(exc.code) from None
    if not value:
        raise ChannelError("credential_missing")
    return value

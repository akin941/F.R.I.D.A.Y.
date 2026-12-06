"""Channel kinds and their fixed facts (Phase 16 D1/D2).

Pure data: no Django model import, so `ops` and the models module can both
read it.
"""

from core.channels import (
    CHANNEL_DISCORD,
    CHANNEL_EMAIL,
    CHANNEL_KINDS,
    CHANNEL_SIGNAL,
    CHANNEL_SLACK,
    CHANNEL_TELEGRAM,
)

KINDS = CHANNEL_KINDS

# The vault connector (a `channel_*` stub manifest, N2) and the credential
# names each kind's adapter reads. Signal stores no key (D5).
VAULT_CONNECTOR = {kind: f"channel_{kind}" for kind in KINDS}
CREDENTIAL_NAMES = {
    CHANNEL_TELEGRAM: ("bot_token",),
    CHANNEL_DISCORD: ("bot_token",),
    CHANNEL_SLACK: ("app_token", "bot_token"),
    CHANNEL_SIGNAL: (),
    CHANNEL_EMAIL: ("imap_password", "smtp_password"),
}
# Telegram falls back to the `TELEGRAM_BOT_TOKEN` env var (D1).
ENV_FALLBACK = {CHANNEL_TELEGRAM: {"bot_token": "TELEGRAM_BOT_TOKEN"}}

# Chat kinds pair through a sender-created request (D2); email pairing is
# owner-initiated only (D6), so an unknown email sender always gets silence.
CHAT_KINDS = frozenset({CHANNEL_TELEGRAM, CHANNEL_DISCORD, CHANNEL_SLACK, CHANNEL_SIGNAL})

PAIRING_REPLY = "reply"
PAIRING_SILENT = "silent"


def default_pairing_mode(kind):
    """`reply` for Telegram (today's behaviour), `silent` for every other kind."""
    return PAIRING_REPLY if kind == CHANNEL_TELEGRAM else PAIRING_SILENT

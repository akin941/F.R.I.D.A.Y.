from django.apps import AppConfig


class ChannelsConfig(AppConfig):
    """Phase 16 (ADR-020 Proposed): reach Friday from the chat apps the
    owner already uses -- outbound-only adapters, sender pairing, one
    low-trust inbound pipeline.

    May import `core`, `workspaces`, `accounts`, `audit`, `assistant`,
    `tools` and `connectors.credentials` (vault reads); never `approvals`
    (a channel creates no card), `agents` or `flows`. Only `ops` and `hud`
    may import `channels` (import-linter)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "channels"
    label = "channels"

    def ready(self):
        # The real adapters (Phase 16 D3+). Registering one opens nothing:
        # each only dials out, from `manage.py run_channels` (Telegram and
        # Signal poll, D3/D5; email polls IMAP every 2 minutes, D6; Discord
        # and Slack hold a websocket session,
        # D4) and from a worker sending a reply.
        from channels.adapters import get_adapter, register_adapter
        from channels.adapters.discord import DiscordAdapter
        from channels.adapters.mail import EmailAdapter
        from channels.adapters.signal import SignalAdapter
        from channels.adapters.slack import SlackAdapter
        from channels.adapters.telegram import TelegramAdapter

        for adapter_class in (
            TelegramAdapter,
            DiscordAdapter,
            SlackAdapter,
            SignalAdapter,
            EmailAdapter,
        ):
            if get_adapter(adapter_class.kind) is None:
                register_adapter(adapter_class())

        # D7: the outbound gated write `channel_send`, registered into
        # `tools.registry` like a connector manifest's writes.
        from channels import send

        send.register()

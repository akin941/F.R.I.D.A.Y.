from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "integrations"

    def ready(self):
        # Phase 16 D3: Telegram's web-minted `/link <code>` runs as a
        # `channels` chat command (integrations owns the link code;
        # `channels` never imports integrations).
        from channels.commands import register_command
        from core.channels import CHANNEL_TELEGRAM
        from integrations.tasks import LINK_COMMAND, handle_link

        register_command(CHANNEL_TELEGRAM, LINK_COMMAND, handle_link)

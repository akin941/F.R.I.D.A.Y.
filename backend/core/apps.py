from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Friday Core"

    def ready(self):
        # Phase 18 D5: `core.events` imports no `django.conf`; its handler
        # budget is pushed in here.
        from django.conf import settings

        from core import events

        events.configure(handler_timeout_ms=settings.EVENTS_HANDLER_TIMEOUT_MS)

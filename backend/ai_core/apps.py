from django.apps import AppConfig


class AiCoreConfig(AppConfig):
    name = "ai_core"
    verbose_name = "AI Core"

    def ready(self):
        # Phase 19 D6 (ADR-023): malformed routing chains/hints refuse to
        # start (structure only; preflight `routing_chains` checks the rows).
        from django.conf import settings
        from django.core.exceptions import ImproperlyConfigured

        from ai_core.routing import validate_config

        errors = validate_config(
            getattr(settings, "AI_ROUTING_CHAINS", {}), getattr(settings, "AI_ROUTING_HINTS", {})
        )
        if errors:
            raise ImproperlyConfigured("AI routing: " + "; ".join(errors))

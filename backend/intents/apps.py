from django.apps import AppConfig


class IntentsConfig(AppConfig):
    """Phase 18 D6 (ADR-022 decision 5): standing intents -- one-shot,
    event-scoped, TTL-bounded, notice only. May import only `core`,
    `workspaces`, `accounts`, `audit`; the kinds and their subjects arrive
    through `core.events`, the notice leaves through `core.probes`. Only
    `assistant` (chat drafts), `tools.purge` (the `intent_ids` key) and
    `ops` may import it (import-linter)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "intents"

    def ready(self):
        from intents.handlers import subscribe_all
        from intents.probes import register

        register()
        subscribe_all()

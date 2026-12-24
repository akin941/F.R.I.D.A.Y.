from django.apps import AppConfig


class JourneyConfig(AppConfig):
    """Phase 18 D7 (ADR-022): the learning timeline (`/journey`) -- one
    read over approved skill versions, approved memories, approved learned
    facts and standing intents, plus actions that delegate one item at a
    time to the owning app's reversible services. No model of its own. May
    import only `core`, `workspaces`, `accounts`, `audit`, `skills`,
    `memory` and `intents`; only `ops` may import it (import-linter)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "journey"

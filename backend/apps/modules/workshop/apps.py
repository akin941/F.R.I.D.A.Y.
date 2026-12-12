from django.apps import AppConfig


class WorkshopConfig(AppConfig):
    """Phase 7 (ADR-026): Workshop, the first module pack -- declarative 3D
    builds. Optional and off by default (`WORKSHOP_ENABLED`); only the
    composition root (`config/`) names it, and no kernel app imports it
    (import-linter). It may import kernel apps; it never imports `config`.

    `ready()` registers the pack's preflight row with the kernel's
    registration point (`ops.extensions`): the kernel never looks the pack
    up. Phase 7b D4: it also registers the `workshop.design` voice route with
    `assistant.extensions` while WORKSHOP_VOICE_ROUTE is true (with the pack
    off, `ready()` never runs and the route does not exist)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.modules.workshop"
    label = "workshop"
    verbose_name = "Workshop"

    def ready(self):
        from apps.modules.workshop.preflight import register
        from apps.modules.workshop.voice_route import sync_registration

        register()
        sync_registration()

from django.apps import AppConfig


class WorkshopConfig(AppConfig):
    """Phase 7 (ADR-026): Workshop, the first module pack -- declarative 3D
    builds. Optional and off by default (`WORKSHOP_ENABLED`); only the
    composition root (`config/`) names it, and no kernel app imports it
    (import-linter). It may import kernel apps; it never imports `config`.

    `ready()` registers the pack's preflight row with the kernel's
    registration point (`ops.extensions`): the kernel never looks the pack
    up."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.modules.workshop"
    label = "workshop"
    verbose_name = "Workshop"

    def ready(self):
        from apps.modules.workshop.preflight import register

        register()

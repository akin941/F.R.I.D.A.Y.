from django.apps import AppConfig


class TasksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tasks"

    def ready(self):
        # Phase 12 D1: the `tasks.due_today` / `tasks.overdue` probes.
        from tasks.probes import register

        register()
        # Phase 17 D9: the MCP-only gated `task_create` card.
        from tasks.task_create import register as register_task_create

        register_task_create()
        # Phase 18 D5: the `tasks.completed` event kind (core.events).
        from tasks.event_kinds import register as register_event_kinds

        register_event_kinds()

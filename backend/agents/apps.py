from django.apps import AppConfig


class AgentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "agents"

    def ready(self):
        import agents.signals  # noqa: F401 -- connects the approval-resume receiver
        from agents.delegate import DELEGATE_TOOL, build_spec
        from tools.registry import get_read_tool, register_read_tool

        # Phase 17 D7: the `agent_delegate` async read (web channel only).
        if get_read_tool(DELEGATE_TOOL) is None:
            register_read_tool(build_spec())

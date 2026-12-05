from django.apps import AppConfig


class McpServerConfig(AppConfig):
    """Friday as an MCP server (Phase 17 D9, ADR-021 decision 10): one
    Streamable HTTP endpoint for a local coding agent. No models: it reads
    other apps through their scoped querysets and proposes cards through
    `approvals.services.create_request`."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "mcp_server"

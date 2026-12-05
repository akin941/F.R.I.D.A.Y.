from django.apps import AppConfig


class SandboxConfig(AppConfig):
    """Phase 17 D8 (ADR-021 decision 9): owner-approved code runs.

    `sandbox` registers the gated `code_run` tool into `tools.registry` at
    startup; an approved card runs once in the network-less `code-runner`
    sidecar (`sandbox/docker/code_runner.py`, compose profile `sandbox`),
    called by the worker only. One-way imports (import-linter): it may
    import core, workspaces, accounts, audit and tools -- never assistant,
    approvals, agents, flows or connectors -- and nothing but `ops` imports
    it."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "sandbox"

    def ready(self):
        from sandbox.code_run import register

        register()

from django.apps import AppConfig


class FlowsConfig(AppConfig):
    """Phase 14 (ADR-019 Proposed): owner-authored automation flows.
    May import `core`, `workspaces`, `accounts`, `audit`, `tools`,
    `ai_core` and the memory scrubber; no app imports `flows` except
    `assistant`, `hud` and `ops` (import-linter)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "flows"

    def ready(self):
        # Phase 20 D5: `checks` registers the poll triggers' seen-window
        # boot check.
        from flows import checks, signals  # noqa: F401 -- connects the decision receiver

        # Phase 18 D5: the `flows.run_finished` event kind (core.events).
        from flows.event_kinds import register as register_event_kinds

        register_event_kinds()

        # Phase 20 D3: event triggers -- the emit-context provider (the
        # executing run's depth) and the queue subscriber.
        from flows.triggers import register as register_triggers

        register_triggers()

        # Phase 20 D4: the notices bridge -- unattended runs that left
        # messages reach the owner as one heartbeat notice each (flow name
        # and link only, never the text).
        from flows.probes import register as register_probes

        register_probes()

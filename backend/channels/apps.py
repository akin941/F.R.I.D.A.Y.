from django.apps import AppConfig


class ChannelsConfig(AppConfig):
    """Phase 16 (ADR-020 Proposed): reach Friday from the chat apps the
    owner already uses -- outbound-only adapters, sender pairing, one
    low-trust inbound pipeline.

    May import `core`, `workspaces`, `accounts`, `audit`, `assistant`,
    `tools` and `connectors.credentials` (vault reads); never `approvals`
    (a channel creates no card), `agents` or `flows`. Only `ops` and `hud`
    may import `channels` (import-linter)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "channels"
    label = "channels"

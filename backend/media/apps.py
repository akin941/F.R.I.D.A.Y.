from django.apps import AppConfig


class MediaConfig(AppConfig):
    """Phase 19 D7 (ADR-023 decision 7): generated images and the gated
    `image_generate` tool.

    `media` registers the tool into `tools.registry` at startup; an approved
    card runs once in the worker through the gateway's `generate_image`, and
    the image is stored in Postgres (`GeneratedImage.image`, a BinaryField --
    no files on disk). One-way imports (import-linter): it may import core,
    workspaces, audit, ai_core and `tools.registry` only -- never assistant,
    approvals (string FK only), connectors, flows, proactive, memory,
    skills, channels or voice -- and only `tools.purge` (the `image_ids`
    key), `ops` and the URL root import it."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "media"

    def ready(self):
        from media.image_generate import register

        register()

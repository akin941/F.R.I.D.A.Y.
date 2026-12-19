from django.apps import AppConfig


class AttachmentsConfig(AppConfig):
    """Phase 22 D1 (ADR-028 decision 1): the files the owner attaches to a
    chat -- storage, cleaning, trash and retention. It knows nothing about
    conversations: the link to a message belongs to `assistant`. One-way
    imports (import-linter): it may import core, workspaces, accounts, audit,
    ai_core and knowledge only, and only `assistant`, `tools.purge` (the
    `attachment_ids` key), `ops` and the URL root import it."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "attachments"

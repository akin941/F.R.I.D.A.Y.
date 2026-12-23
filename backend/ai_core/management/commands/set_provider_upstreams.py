"""Limit an OpenRouter row to named upstream hosts (Phase 23 D1, ADR-023) --
audited.

OpenRouter forwards a request to one of several upstream hosts. Every chat
and embedding request already demands no retention (`ai_core.upstreams`);
`ModelProvider.upstream_providers` adds `provider.only`, so a request goes to
one of the named hosts or fails. The row may receive personal data only while
the list is non-empty (D2). The admin shows the field read-only; this command
is the one sanctioned way to change it. Every valid request for an existing
row -- a no-op, or a list refused for that row, included -- writes one
`ai_core.provider_upstreams_set` audit row. Malformed input and an unknown
provider name are errors that touch nothing and write no row.

A list is accepted only for a chat or embedding row that points at
OpenRouter (it would mean nothing elsewhere); `--clear` is always allowed.

    manage.py set_provider_upstreams openrouter amazon-bedrock google-vertex
    manage.py set_provider_upstreams openrouter --clear
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ai_core import upstreams
from ai_core.models import ModelProvider

# ADR-003 keeps ai_core free of business-app imports; this operator command
# shares the `set_provider_personal_data` exception (pyproject.toml
# `ignore_imports`): the change must be audited and `record_audit` is the
# only sanctioned audit writer. No gateway/runtime code path imports it.
from audit.services import record_audit


class Command(BaseCommand):
    help = "Set the allowed upstream hosts of one OpenRouter ModelProvider (audited)."

    def add_arguments(self, parser):
        parser.add_argument("provider", help="ModelProvider.name, e.g. openrouter")
        parser.add_argument("slugs", nargs="*", help="Upstream slugs, e.g. amazon-bedrock")
        parser.add_argument("--clear", action="store_true", help="Remove every restriction.")

    def handle(self, *args, **options):
        slugs = list(options["slugs"])
        if bool(slugs) == options["clear"]:
            raise CommandError("Give one or more upstream slugs, or --clear.")
        problem = upstreams.upstream_slugs_error(slugs)
        if problem:
            raise CommandError(f"Upstreams refused: {problem}.")
        with transaction.atomic():
            provider = (
                ModelProvider.objects.select_for_update().filter(name=options["provider"]).first()
            )
            if provider is None:
                raise CommandError(f"No ModelProvider named {options['provider']!r}.")
            previous = provider.upstream_providers
            refused = bool(slugs) and not upstreams.carries_no_retention(provider)
            changed = not refused and previous != slugs
            if changed:
                provider.upstream_providers = slugs
                provider.save(update_fields=["upstream_providers", "updated_at"])
            record_audit(
                action="ai_core.provider_upstreams_set",
                resource=provider,
                metadata={
                    "via": "management_command",
                    "provider": provider.name,
                    "previous": previous,
                    "requested": slugs,
                    "changed": changed,
                    "refused": refused,
                },
            )
        if refused:
            raise CommandError(
                f"{provider.name}: refused -- upstreams apply only to an OpenRouter chat or "
                "embedding row."
            )
        now = ", ".join(slugs) or "any no-retention upstream"
        suffix = "" if changed else " (unchanged)"
        self.stdout.write(self.style.SUCCESS(f"{provider.name}: upstreams {now}{suffix}."))
        if provider.personal_data_allowed and upstreams.no_retention_gap(provider):
            self.stdout.write(
                self.style.WARNING(
                    f"{provider.name}: personal data is now refused for this row until "
                    "upstreams are set again."
                )
            )

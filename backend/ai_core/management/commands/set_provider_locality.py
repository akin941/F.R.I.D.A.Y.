"""Declare one provider local or cloud (Phase 19 D3, ADR-023) -- audited.

`ModelProvider.locality` says whether a call to the row stays on this Mac.
`ai_core/migrations/0020` backfilled it from data and `seed_ai_defaults`
sets it for the rows it creates; this command is the one sanctioned way to
change it afterwards (the admin shows it read-only). Every run -- a no-op
included, so an attempted change is never silent -- writes one
`ai_core.provider_locality_changed` audit row.

`--local` is refused unless the row passes the loopback rule right now
(`ai_core.routing.effective_locality(row, declared="local")`: a fake row,
or a `base_url` host in `127.0.0.0/8`, `::1`, `localhost` or
`host.docker.internal`; an empty `base_url` and `.local` names are cloud).
The gateway re-checks the same rule on every call, so a row later edited
to a cloud host counts as cloud anyway; this refusal only keeps the stored
value honest. `--cloud` is always allowed (a fake row stays effectively
local: it makes no network request at all).

    manage.py set_provider_locality <provider-name> --local
    manage.py set_provider_locality <provider-name> --cloud
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ai_core.models import ModelProvider
from ai_core.routing import CLOUD, LOCAL, effective_locality

# ADR-003 keeps ai_core free of business-app imports; this operator command
# shares the `set_provider_personal_data` exception (pyproject.toml
# `ignore_imports`): the change must be audited and `record_audit` is the
# only sanctioned audit writer. No gateway/runtime code path imports it.
from audit.services import record_audit


class Command(BaseCommand):
    help = "Declare one ModelProvider local or cloud (audited)."

    def add_arguments(self, parser):
        parser.add_argument("provider", help="ModelProvider.name, e.g. ollama-local")
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument(
            "--local", action="store_true", help="Calls stay on this Mac (loopback host only)."
        )
        group.add_argument("--cloud", action="store_true", help="Calls leave this Mac.")

    def handle(self, *args, **options):
        wanted = LOCAL if options["local"] else CLOUD
        with transaction.atomic():
            provider = (
                ModelProvider.objects.select_for_update().filter(name=options["provider"]).first()
            )
            if provider is None:
                raise CommandError(f"No ModelProvider named {options['provider']!r}.")
            previous = provider.locality
            qualifies = effective_locality(provider, declared=LOCAL) == LOCAL
            refused = wanted == LOCAL and not qualifies
            changed = not refused and previous != wanted
            if changed:
                provider.locality = wanted
                provider.save(update_fields=["locality", "updated_at"])
            record_audit(
                action="ai_core.provider_locality_changed",
                resource=provider,
                metadata={
                    "via": "management_command",
                    "provider": provider.name,
                    "provider_type": provider.provider_type,
                    "previous": previous,
                    "requested": wanted,
                    "locality": provider.locality,
                    "changed": changed,
                    "refused": refused,
                },
            )
        if refused:
            raise CommandError(
                f"{provider.name}: refused --local -- its base_url host is not loopback "
                "(127.0.0.0/8, ::1, localhost or host.docker.internal)."
            )
        suffix = "" if changed else " (unchanged)"
        self.stdout.write(self.style.SUCCESS(f"{provider.name}: locality {wanted}{suffix}."))

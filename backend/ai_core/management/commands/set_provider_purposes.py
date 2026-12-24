"""Limit a provider row to named purposes (Phase 23 D13, ADR-023) -- audited.

`ModelProvider.allowed_purposes` lists the only purposes a row may serve, as
primary or fallback; empty means every purpose. The gateway applies it before
any ordering (`ai_core.purposes`). The admin shows the field read-only; this
command is the one sanctioned way to change it. Every valid request for an
existing row -- a no-op, or one refused for that row, included -- writes one
`ai_core.provider_purposes_set` audit row. Malformed input and an unknown
provider name are errors that touch nothing and write no row.

Refused for a row: a purpose the settings do not name, or of another
capability (a typing error would silently serve nothing). `chat` is never
listed. For the Mac's own model (`apple-local`) only a purpose that ADR-023
lists after a measurement is accepted, and `--clear` is refused, because empty
means "every purpose" elsewhere and nothing there.

    manage.py set_provider_purposes ollama-local memory.extraction ops.preflight
    manage.py set_provider_purposes ollama-local --clear
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ai_core import metering, purposes
from ai_core.models import ModelProvider

# ADR-003 keeps ai_core free of business-app imports; this operator command
# shares the `set_provider_personal_data` exception (pyproject.toml
# `ignore_imports`): the change must be audited and `record_audit` is the
# only sanctioned audit writer. No gateway/runtime code path imports it.
from audit.services import record_audit

PREFLIGHT = "ops.preflight"


class Command(BaseCommand):
    help = "Set the only purposes one ModelProvider may serve (audited)."

    def add_arguments(self, parser):
        parser.add_argument("provider", help="ModelProvider.name, e.g. ollama-local")
        parser.add_argument("purposes", nargs="*", help="Purposes, e.g. memory.extraction")
        parser.add_argument("--clear", action="store_true", help="Allow every purpose again.")

    def handle(self, *args, **options):
        wanted = list(options["purposes"])
        if bool(wanted) == options["clear"]:
            raise CommandError("Give one or more purposes, or --clear.")
        problem = purposes.list_error(wanted)
        if problem:
            raise CommandError(f"Purposes refused: {problem}.")
        with transaction.atomic():
            provider = (
                ModelProvider.objects.select_for_update().filter(name=options["provider"]).first()
            )
            if provider is None:
                raise CommandError(f"No ModelProvider named {options['provider']!r}.")
            previous = provider.allowed_purposes
            refusal = self._refusal(provider, wanted)
            changed = not refusal and previous != wanted
            if changed:
                provider.allowed_purposes = wanted
                provider.save(update_fields=["allowed_purposes", "updated_at"])
            record_audit(
                action="ai_core.provider_purposes_set",
                resource=provider,
                metadata={
                    "via": "management_command",
                    "provider": provider.name,
                    "previous": previous,
                    "requested": wanted,
                    "changed": changed,
                    "refused": bool(refusal),
                },
            )
        if refusal:
            raise CommandError(f"{provider.name}: refused -- {refusal}.")
        now = ", ".join(wanted) or "every purpose"
        suffix = "" if changed else " (unchanged)"
        self.stdout.write(self.style.SUCCESS(f"{provider.name}: serves {now}{suffix}."))
        if wanted and PREFLIGHT not in wanted:
            self.stdout.write(
                self.style.WARNING(
                    f"{provider.name}: `manage.py preflight` cannot try this row without "
                    f"{PREFLIGHT} in the list."
                )
            )

    @staticmethod
    def _refusal(provider, wanted):
        """Why this row may not get this list ("" = it may)."""
        if purposes.is_apple_local(provider):
            if not wanted:
                return "the Mac's own model always has a list"
            outside = [p for p in wanted if p not in purposes.APPLE_LOCAL_PURPOSES]
            if outside:
                return f"not measured and accepted in ADR-023: {', '.join(outside)}"
            return ""
        unknown = [p for p in wanted if p not in metering.known_purposes()]
        if unknown:
            return f"unknown purposes: {', '.join(unknown)}"
        # `ops.preflight` is pinned to a row of any capability.
        other = [
            p
            for p in wanted
            if p != PREFLIGHT and metering.purpose_capability(p) != provider.capability
        ]
        if other:
            return f"not purposes of a {provider.capability} row: {', '.join(other)}"
        return ""

"""Flag one provider row for image inputs (Phase 7b D5/D6, ADR-027
decision 3) -- audited.

`ModelProvider.supports_vision` (chat rows) lets `complete(...,
images=...)` send pictures to the row; `supports_image_reference` (image
rows) lets `generate_image(..., reference_image=...)` send it a reference
image. Every real row starts off: turning one on is an owner step, taken
after checking that the model really accepts images (a row that does not
fails those calls, and a cloud row sees the whole picture). The admin
shows both read-only; this command is the one sanctioned way to change
them. Every run -- a no-op or a refusal included, so an attempted change
is never silent -- writes one `ai_core.provider_image_inputs_changed` audit
row (names and booleans only).

`--vision on` is refused for a row that is not a chat row and
`--reference on` for a row that is not an image row (the flag would mean
nothing there); `off` is always allowed.

    manage.py set_provider_image_inputs <provider-name> --vision on|off
    manage.py set_provider_image_inputs <provider-name> --reference on|off
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ai_core.models import ModelProvider

# ADR-003 keeps ai_core free of business-app imports; this operator command
# shares the `set_provider_locality` exception (pyproject.toml
# `ignore_imports`): the change must be audited and `record_audit` is the
# only sanctioned audit writer. No gateway/runtime code path imports it.
from audit.services import record_audit

_FLAGS = (
    # option, model field, the capability the flag means something on
    ("vision", "supports_vision", ModelProvider.Capability.CHAT),
    ("reference", "supports_image_reference", ModelProvider.Capability.IMAGE),
)


class Command(BaseCommand):
    help = "Flag one ModelProvider for image inputs (vision / reference image; audited)."

    def add_arguments(self, parser):
        parser.add_argument("provider", help="ModelProvider.name, e.g. openrouter")
        parser.add_argument(
            "--vision", choices=("on", "off"), help="Chat rows: may receive pictures."
        )
        parser.add_argument(
            "--reference", choices=("on", "off"), help="Image rows: may receive a reference image."
        )

    def handle(self, *args, **options):
        requested = {
            field: options[option] == "on"
            for option, field, _ in _FLAGS
            if options.get(option) is not None
        }
        if not requested:
            raise CommandError("Give --vision on|off and/or --reference on|off.")
        with transaction.atomic():
            provider = (
                ModelProvider.objects.select_for_update().filter(name=options["provider"]).first()
            )
            if provider is None:
                raise CommandError(f"No ModelProvider named {options['provider']!r}.")
            previous = {field: getattr(provider, field) for _, field, _ in _FLAGS}
            refused = [
                field
                for _, field, capability in _FLAGS
                if requested.get(field) and provider.capability != capability
            ]
            changed = []
            if not refused:
                for field, value in requested.items():
                    if getattr(provider, field) != value:
                        setattr(provider, field, value)
                        changed.append(field)
                if changed:
                    provider.save(update_fields=[*changed, "updated_at"])
            record_audit(
                action="ai_core.provider_image_inputs_changed",
                resource=provider,
                metadata={
                    "via": "management_command",
                    "provider": provider.name,
                    "provider_type": provider.provider_type,
                    "capability": provider.capability,
                    "previous": previous,
                    "requested": requested,
                    "now": {field: getattr(provider, field) for _, field, _ in _FLAGS},
                    "changed": changed,
                    "refused": refused,
                },
            )
        if refused:
            raise CommandError(
                f"{provider.name}: refused -- a {provider.capability} row cannot take "
                f"{', '.join(refused)} (vision: chat rows; reference: image rows)."
            )
        now = ", ".join(f"{field}={getattr(provider, field)}" for field in requested)
        suffix = "" if changed else " (unchanged)"
        self.stdout.write(self.style.SUCCESS(f"{provider.name}: {now}{suffix}."))

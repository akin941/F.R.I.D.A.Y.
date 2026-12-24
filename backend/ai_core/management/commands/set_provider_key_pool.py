"""Set one provider's key pool (Phase 19 D6, ADR-023) -- audited.

A row's pool is slot 0 (its `api_key_env_var`, unchanged here) plus up to
seven more env var NAMES in `ModelProvider.api_key_env_vars`. This command
is the one sanctioned way to change that list (the admin shows it
read-only). It takes NAMES only and never reads, prints or records a value:
the keys stay in env (`.env`), the owner's own keys for that provider,
within its terms.

Every name must match `ai_core.pools.NAME_PATTERN` (`..._API_KEY` /
`..._KEY`, optionally `_<n>`) and must not start with a denied prefix
(`DJANGO_`, `DATABASE_`, `POSTGRES_`, `REDIS_`, `CELERY_`, `SECRET_`,
`FRIDAY_`, `AWS_`, `GITHUB_`, `SSH_`, `AGE_`, `NODE_SIGNING_`, `MINIO_`), so
the gateway can never be pointed at an unrelated secret. No duplicates, not
slot 0's name, at most 8 slots in all. A refused run changes nothing.

Every run -- a refusal or a no-op included, so an attempted change is never
silent -- writes one `ai_core.provider_key_pool_changed` audit row with the
previous and requested NAMES (never a value).

    manage.py set_provider_key_pool <provider-name> VAR [VAR ...]
    manage.py set_provider_key_pool <provider-name> --clear   # pool size 1
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ai_core import PROVIDER_KEY_ENV_VARS, pools
from ai_core.models import ModelProvider

# ADR-003 keeps ai_core free of business-app imports; this operator command
# shares the `set_provider_personal_data` exception (pyproject.toml
# `ignore_imports`): the change must be audited and `record_audit` is the
# only sanctioned audit writer. No gateway/runtime code path imports it.
from audit.services import record_audit


class Command(BaseCommand):
    help = "Set one ModelProvider's key pool (env var NAMES, audited)."

    def add_arguments(self, parser):
        parser.add_argument("provider", help="ModelProvider.name, e.g. openrouter")
        parser.add_argument(
            "names", nargs="*", help="Env var NAMES for slots 1..7 (never the key values)."
        )
        parser.add_argument(
            "--clear", action="store_true", help="Remove every extra slot (pool size 1)."
        )

    def handle(self, *args, **options):
        names = list(options["names"])
        if options["clear"] and names:
            raise CommandError("Pass env var names or --clear, not both.")
        if not options["clear"] and not names:
            raise CommandError("Pass at least one env var name, or --clear.")
        with transaction.atomic():
            provider = (
                ModelProvider.objects.select_for_update().filter(name=options["provider"]).first()
            )
            if provider is None:
                raise CommandError(f"No ModelProvider named {options['provider']!r}.")
            previous = list(provider.api_key_env_vars or [])
            errors = pools.pool_errors(provider.api_key_env_var, names)
            if provider.provider_type == ModelProvider.ProviderType.FAKE and names:
                errors.append("a fake row reads no key")
            refused = bool(errors)
            changed = not refused and previous != names
            if changed:
                provider.api_key_env_vars = names
                provider.save(update_fields=["api_key_env_vars", "updated_at"])
            record_audit(
                action="ai_core.provider_key_pool_changed",
                resource=provider,
                metadata={
                    "via": "management_command",
                    "provider": provider.name,
                    # Env var NAMES only -- never a value.
                    "slot0": provider.api_key_env_var,
                    "previous": previous,
                    "requested": names,
                    "pool_size": 1 + len(provider.api_key_env_vars or []),
                    "changed": changed,
                    "refused": refused,
                },
            )
        if refused:
            raise CommandError(f"{provider.name}: refused -- " + "; ".join(errors))
        unguarded = [name for name in names if name not in PROVIDER_KEY_ENV_VARS]
        if unguarded:
            self.stdout.write(
                "Note: not in ai_core.PROVIDER_KEY_ENV_VARS (the test suite does not unset "
                f"them; prefer <slot-0 name>_<n>): {', '.join(unguarded)}"
            )
        suffix = "" if changed else " (unchanged)"
        self.stdout.write(
            self.style.SUCCESS(
                f"{provider.name}: key pool of {1 + len(names)} slot(s){suffix}. "
                "Set the values in .env only."
            )
        )

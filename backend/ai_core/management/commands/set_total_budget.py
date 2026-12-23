"""Set the monthly limit over every gateway call (Phase 23 D3, ADR-023) --
audited.

The `total_monthly` AIBudget row (`purposes` `["*"]`) is created by migration
and by `seed_ai_defaults` and never overwritten by them; this command changes
its limit. It also puts the row back in force: a missing row is created, an
inactive one is switched on and its `purposes` are `["*"]` again. External
harness CLI runs use other keys and are not counted. `0` stops every paid
call; local calls cost nothing and keep working.

Every valid amount -- one that changes nothing included -- writes an
`ai_core.total_budget_set` audit row. An invalid amount is an error that
touches nothing and writes no row.

    manage.py set_total_budget 10
    manage.py set_total_budget 12.50
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ai_core import budgets
from ai_core.models import AIBudget

# ADR-003 keeps ai_core free of business-app imports; this operator command
# shares the `set_provider_personal_data` exception (pyproject.toml
# `ignore_imports`): the change must be audited and `record_audit` is the
# only sanctioned audit writer. No gateway/runtime code path imports it.
from audit.services import record_audit


def _text(amount):
    return None if amount is None else f"{amount.normalize():f}"


class Command(BaseCommand):
    help = "Set the total monthly AI budget in USD (audited)."

    def add_arguments(self, parser):
        parser.add_argument("usd", help="Monthly limit in USD with a decimal point, e.g. 10")

    def handle(self, *args, **options):
        amount = budgets.parse_usd(options["usd"])
        if amount is None:
            raise CommandError(
                "The limit must be a USD amount such as 10 or 12.50 "
                "(zero or more, at most 4 decimals, decimal point)."
            )
        with transaction.atomic():
            budget, created = AIBudget.objects.select_for_update().get_or_create(
                name=budgets.TOTAL_BUDGET_NAME,
                defaults={"purposes": [budgets.ALL_PURPOSES], "monthly_limit_usd": amount},
            )
            previous = {
                "monthly_limit_usd": None if created else _text(budget.monthly_limit_usd),
                "is_active": None if created else budget.is_active,
                "purposes": None if created else budget.purposes,
            }
            wanted = {
                "monthly_limit_usd": amount,
                "is_active": True,
                "purposes": [budgets.ALL_PURPOSES],
            }
            changed = [field for field, value in wanted.items() if getattr(budget, field) != value]
            if changed:
                for field in changed:
                    setattr(budget, field, wanted[field])
                budget.save(update_fields=[*changed, "updated_at"])
            record_audit(
                action="ai_core.total_budget_set",
                resource=budget,
                metadata={
                    "via": "management_command",
                    "budget": budget.name,
                    "monthly_limit_usd": _text(amount),
                    "previous": previous,
                    "created": created,
                    "changed": changed,
                },
            )
        suffix = "" if created or changed else " (unchanged)"
        self.stdout.write(
            self.style.SUCCESS(f"{budget.name}: {_text(amount)} USD a month{suffix}.")
        )

"""Which budgeted purposes does a provider row serve? (Phase 19 D3/D10)

Shared by `seed_ai_defaults --fill-ceilings` (the upgrade table it prints)
and preflight `provider_pricing` / `ai_budgets`. "Serves" means: the row
is among the candidates the gateway's own selection
(`InferenceGateway._select_providers`, primary + fallback -- or the whole
chain of a chained purpose -- tiers and hints included, personal-data
filter off, no ceiling filter, cooldowns ignored) returns for that purpose's
capability right now. Reads only; no model call.
"""

from ai_core import budgets, metering
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider

_TOKEN_CAPABILITIES = {ModelProvider.Capability.CHAT, ModelProvider.Capability.EMBEDDING}


def budgeted_purposes():
    """Every purpose an active AIBudget covers, sorted: the ones it names and,
    for a `*` budget (Phase 23 D3), every known purpose it covers."""
    known = metering.known_purposes()
    purposes = set()
    for budget in AIBudget.objects.filter(is_active=True):
        named = set(budget.purposes or []) - {budgets.ALL_PURPOSES}
        purposes |= {p for p in named | known if budgets.covers(budget, p)}
    return sorted(purposes)


def purposes_served(provider, purposes):
    """The subset of `purposes` the gateway would currently route to
    `provider` (as primary or fallback)."""
    gateway = InferenceGateway()
    served = []
    for purpose in purposes:
        if metering.purpose_capability(purpose) != provider.capability:
            continue
        selected = gateway._select_providers(
            capability=provider.capability,
            purpose=purpose,
            personal_data=False,
            apply_cooldown=False,
        )
        if any(candidate.pk == provider.pk for candidate in selected):
            served.append(purpose)
    return served


def unpriced_metered_rows():
    """Active chat/embedding rows that are metered (cloud or priced) and
    have neither a non-zero price nor a ceiling -- the rows the D3 upgrade
    step is about -- by priority, name."""
    rows = []
    for provider in ModelProvider.objects.filter(
        is_active=True, capability__in=list(_TOKEN_CAPABILITIES)
    ).order_by("priority", "name"):
        if metering.is_metered(provider) and not metering.has_price_or_ceiling(provider):
            rows.append(provider)
    return rows


def budgets_covering(purpose):
    return [budget.name for budget in budgets.budgets_for(purpose)]

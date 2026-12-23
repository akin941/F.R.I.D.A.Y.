"""Metered rows, ceilings and worst-case estimates (Phase 19 D3/D4, ADR-023).

A provider row is METERED when a call to it can cost money the budgets must
see: it is (effectively, `ai_core.routing.effective_locality`) cloud, or it
carries any configured price. Every metered attempt is reserved before the
network (`ai_core.reservations`) at its WORST-CASE estimate:

- chat: input tokens ~ characters / 4 over the messages, output tokens = the
  adapter's effective cap (`ai_core.adapters.effective_max_output_tokens`:
  Anthropic always sends one, OpenAI-compatible only the caller's or the
  row's `max_output_tokens`), each priced at max(configured price, ceiling);
- embedding: input tokens only;
- image (Phase 19 D7): max(`price_per_image`, `ceiling_price_per_image`)
  x n images;
- audio (STT/TTS): unchanged -- the configured per-second / per-character
  price (`InferenceGateway._audio_unit_cost`), no ceiling fields.

No ceiling, no budgeted call: a metered chat/embedding row with neither a
non-zero price nor a ceiling, or (chat) with an unknown effective cap, is
skipped (`skipped:no_ceiling`) for every purpose an active `AIBudget`
covers, and preflight `provider_pricing` FAILs on it. Unbudgeted purposes
are unaffected -- with the `total_monthly` budget (Phase 23 D3) active there
are none, so such a row serves nothing.

`PLACEHOLDER_PRICES` is the one table of seeded placeholder prices /
ceilings / output caps (seed for NEW rows, `seed_ai_defaults
--fill-ceilings` for existing ones, preflight's "verify" WARN). They are
placeholders, never a vendor quote: the owner verifies them against each
provider's current price list.

Pure: no database writes, no business import (ADR-002).
"""

from decimal import Decimal

from django.conf import settings

from ai_core.adapters import effective_max_output_tokens
from ai_core.budgets import EXTERNAL_PURPOSES
from ai_core.models import ModelProvider
from ai_core.routing import CLOUD, effective_locality

ZERO = Decimal("0")
_MTOK = Decimal(1_000_000)
_COST_PRECISION = Decimal("0.000001")
CHARS_PER_TOKEN = 4
NO_CEILING = "no_ceiling"

_TOKEN_CAPABILITIES = {ModelProvider.Capability.CHAT, ModelProvider.Capability.EMBEDDING}

# Placeholder figures (USD per million tokens), keyed by seeded row name.
# `price_*` become the row's configured price, `ceiling_*` its ceiling and
# `max_output_tokens` its output cap (OpenAI-compatible chat rows). VERIFY
# each against the provider's current price list -- they are deliberately
# on the high side of what each default model cost when written.
PLACEHOLDER_PRICES = {
    "openai-primary": {
        "input_price_per_mtok": Decimal("0.25"),
        "output_price_per_mtok": Decimal("2.0"),
        "max_output_tokens": 4096,
    },
    "openai-embedding-primary": {"input_price_per_mtok": Decimal("0.02")},
    "nvidia-nim": {
        "ceiling_input_price_per_mtok": Decimal("0.5"),
        "ceiling_output_price_per_mtok": Decimal("0.5"),
        "max_output_tokens": 4096,
    },
    "nvidia-nim-embedding": {"ceiling_input_price_per_mtok": Decimal("0.1")},
    "deepseek": {
        "input_price_per_mtok": Decimal("0.6"),
        "output_price_per_mtok": Decimal("2.0"),
        "max_output_tokens": 4096,
    },
    # `openrouter/auto` may route to any hosted model and reports its own
    # cost (`usage.cost`): configured 0, a conservative ceiling.
    "openrouter": {
        "ceiling_input_price_per_mtok": Decimal("15.0"),
        "ceiling_output_price_per_mtok": Decimal("75.0"),
        "max_output_tokens": 4096,
    },
    # Phase 19 D7: `openrouter-image` (seeded disabled) reports its own cost
    # (`usage.cost`); configured 0, a conservative per-image ceiling.
    "openrouter-image": {"ceiling_price_per_image": Decimal("0.2")},
}
# For an owner-added cloud row the table does not name: conservative.
GENERIC_PLACEHOLDER = {
    "chat": {
        "ceiling_input_price_per_mtok": Decimal("15.0"),
        "ceiling_output_price_per_mtok": Decimal("75.0"),
        "max_output_tokens": 4096,
    },
    "embedding": {"ceiling_input_price_per_mtok": Decimal("0.2")},
    # Phase 19 D7: an owner-added cloud image row.
    "image": {"ceiling_price_per_image": Decimal("0.2")},
}
PRICE_FIELDS = (
    "input_price_per_mtok",
    "output_price_per_mtok",
    "ceiling_input_price_per_mtok",
    "ceiling_output_price_per_mtok",
    "price_per_image",
    "ceiling_price_per_image",
)


def placeholder_for(provider):
    """The placeholder fields for this row (named table entry, else the
    generic one for its capability; {} for audio rows)."""
    if provider.name in PLACEHOLDER_PRICES:
        values = dict(PLACEHOLDER_PRICES[provider.name])
    else:
        values = dict(GENERIC_PLACEHOLDER.get(provider.capability, {}))
    if provider.provider_type != ModelProvider.ProviderType.OPENAI_COMPATIBLE:
        values.pop("max_output_tokens", None)
    if provider.capability != ModelProvider.Capability.CHAT:
        values.pop("max_output_tokens", None)
    return values


def at_placeholder(provider):
    """True when every price/ceiling field the placeholder table names for
    this row still holds exactly that placeholder (preflight "verify")."""
    values = PLACEHOLDER_PRICES.get(provider.name)
    if not values:
        return False
    priced = {k: v for k, v in values.items() if k in PRICE_FIELDS}
    return bool(priced) and all(
        getattr(provider, field) is not None and Decimal(getattr(provider, field)) == value
        for field, value in priced.items()
    )


def locality_of(provider):
    return getattr(provider, "_effective_locality", None) or effective_locality(provider)


def is_metered(provider):
    """Cloud (effectively, for this call) or priced."""
    if provider is None:
        return False
    return locality_of(provider) == CLOUD or provider.is_priced


def estimate_prices(provider):
    """`(input, output)` USD per million tokens for worst-case estimates:
    max(configured price, ceiling)."""

    def _max(price, ceiling):
        price = Decimal(price or 0)
        return max(price, Decimal(ceiling)) if ceiling is not None else price

    return (
        _max(provider.input_price_per_mtok, provider.ceiling_input_price_per_mtok),
        _max(provider.output_price_per_mtok, provider.ceiling_output_price_per_mtok),
    )


def has_price_or_ceiling(provider):
    if provider.capability == ModelProvider.Capability.IMAGE:
        return image_price(provider) > 0
    return any(price > 0 for price in estimate_prices(provider))


def image_price(provider):
    """Phase 19 D7: worst-case USD of ONE image on this row --
    max(`price_per_image`, `ceiling_price_per_image`)."""
    price = Decimal(provider.price_per_image or 0)
    ceiling = provider.ceiling_price_per_image
    return max(price, Decimal(ceiling)) if ceiling is not None else price


def image_estimate(provider, count=1):
    """Worst-case USD of one image attempt producing `count` images."""
    return (image_price(provider) * Decimal(max(1, int(count or 1)))).quantize(_COST_PRECISION)


def estimate_tokens(texts):
    """~characters / 4 over `texts`, rounded up (at least 1 when non-empty)."""
    chars = sum(len(str(text or "")) for text in texts)
    return (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def message_tokens(messages):
    return estimate_tokens(message.get("content", "") for message in messages or [])


def unbudgetable_reason(provider, *, capability, params=None):
    """`"no_ceiling"` when this row may NOT serve a budgeted purpose: a
    metered chat/embedding row without a non-zero price or ceiling, or a
    metered chat row whose effective output cap is unknown. None otherwise
    (unmetered rows and audio rows always pass)."""
    if capability == ModelProvider.Capability.IMAGE:
        # Phase 19 D7: a metered image row needs a per-image price/ceiling.
        if is_metered(provider) and image_price(provider) <= 0:
            return NO_CEILING
        return None
    if capability not in _TOKEN_CAPABILITIES or not is_metered(provider):
        return None
    if not has_price_or_ceiling(provider):
        return NO_CEILING
    if (
        capability == ModelProvider.Capability.CHAT
        and effective_max_output_tokens(provider, params or {}) is None
    ):
        return NO_CEILING
    return None


def token_estimate(provider, *, capability, input_tokens, params=None):
    """Worst-case USD of one chat/embedding attempt on this row. An unknown
    output cap counts as 0 output tokens (only reachable for an UNBUDGETED
    purpose: a budgeted one skips such a row first)."""
    price_in, price_out = estimate_prices(provider)
    output_tokens = 0
    if capability == ModelProvider.Capability.CHAT:
        output_tokens = effective_max_output_tokens(provider, params or {}) or 0
    cost = (Decimal(input_tokens) * price_in + Decimal(output_tokens) * price_out) / _MTOK
    return cost.quantize(_COST_PRECISION)


# --- purpose -> capability (preflight's "budgeted purposes a row serves") ---

EMBEDDING_PURPOSES = frozenset({"memory.retrieval", "knowledge.embedding", "knowledge.retrieval"})
STT_PURPOSES = frozenset({"voice.stt", "voice.eval_stt"})
TTS_PURPOSES = frozenset({"voice.tts", "voice.eval_tts"})
IMAGE_PURPOSES = frozenset({"image.generate"})


def purpose_capability(purpose):
    """The provider capability a gateway call under `purpose` selects, or
    None for external-CLI purposes (no provider row)."""
    if purpose in EMBEDDING_PURPOSES:
        return ModelProvider.Capability.EMBEDDING
    if purpose in STT_PURPOSES:
        return ModelProvider.Capability.STT
    if purpose in TTS_PURPOSES:
        return ModelProvider.Capability.TTS
    if purpose in IMAGE_PURPOSES:
        return ModelProvider.Capability.IMAGE
    if purpose in EXTERNAL_PURPOSES:
        return None
    return ModelProvider.Capability.CHAT


def known_purposes():
    """Every purpose the settings name (tier map, untiered list, budgets)."""
    purposes = set(getattr(settings, "AI_PURPOSE_TIERS", {}) or {})
    purposes |= set(getattr(settings, "AI_UNTIERED_PURPOSES", ()) or ())
    purposes.add("chat")
    return purposes

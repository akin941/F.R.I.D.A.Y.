from django.conf import settings
from django.db import models

from core.models import TimestampedModel

# Phase 19 D3: admin help text on every price/ceiling field -- seeded prices
# are placeholders, never a vendor quote.
PRICE_HELP = "USD; verify against the provider's current price list."
CEILING_HELP = (
    "Worst-case USD per million tokens used for budget reservations "
    "(estimate = max(price, ceiling)); verify against the provider's current price list."
)
POOL_HELP = (
    "Extra key slots (env var NAMES, never values); changed only by "
    "manage.py set_provider_key_pool."
)
MAX_OUTPUT_HELP = (
    "OpenAI-compatible rows: sent as max_tokens when the caller sends none; "
    "empty = no cap (a metered row then cannot serve budgeted purposes)."
)
VISION_HELP = (
    "Chat rows: may receive pictures (complete(images=...)); changed only by "
    "manage.py set_provider_image_inputs."
)
REFERENCE_HELP = (
    "Image rows: may receive a reference image (generate_image(reference_image=...)); "
    "changed only by manage.py set_provider_image_inputs."
)
UPSTREAMS_HELP = (
    "OpenRouter chat/embedding rows: the only upstream hosts a request may use "
    "(slugs such as amazon-bedrock); empty = any no-retention upstream, and no "
    "personal data. Changed only by manage.py set_provider_upstreams."
)
PURPOSES_HELP = (
    "The only purposes this row may serve, as primary or fallback (e.g. "
    "memory.extraction); empty = every purpose. Changed only by manage.py "
    "set_provider_purposes."
)


class ModelProvider(TimestampedModel):
    """An LLM provider/model configuration.

    Security rule: real API keys are NEVER stored here — `api_key_env_var`
    holds only the *name* of the environment variable that carries the key.
    """

    class ProviderType(models.TextChoices):
        ANTHROPIC = "anthropic"
        OPENAI_COMPATIBLE = "openai_compatible"
        FAKE = "fake"

    class Locality(models.TextChoices):
        LOCAL = "local"
        CLOUD = "cloud"

    class Capability(models.TextChoices):
        CHAT = "chat"
        EMBEDDING = "embedding"
        STT = "stt"  # speech-to-text (MVP 12)
        TTS = "tts"  # text-to-speech (MVP 12)
        IMAGE = "image"  # image generation (Phase 19 D7)

    name = models.CharField(max_length=100, unique=True)
    provider_type = models.CharField(max_length=30, choices=ProviderType.choices)
    capability = models.CharField(
        max_length=20, choices=Capability.choices, default=Capability.CHAT
    )
    # Only meaningful when capability="embedding"; 0 for chat providers.
    dimension = models.PositiveIntegerField(default=0)
    model_id = models.CharField(max_length=100)
    base_url = models.URLField(blank=True, default="")
    api_key_env_var = models.CharField(max_length=100, blank=True, default="")
    # Phase 19 D6 (ADR-023): the row's key POOL beyond slot 0 -- a JSON list
    # of env var NAMES (slots 1..7; at most 8 slots with `api_key_env_var`),
    # each matching `ai_core.pools.NAME_PATTERN` and no denied prefix.
    # Values only in env, never here. Empty = pool size 1 (the default, no
    # behaviour change). Read-only in the admin; changed only by the audited
    # `manage.py set_provider_key_pool`.
    api_key_env_vars = models.JSONField(default=list, blank=True, help_text=POOL_HELP)
    input_price_per_mtok = models.DecimalField(
        max_digits=10, decimal_places=4, default=0, help_text=PRICE_HELP
    )
    output_price_per_mtok = models.DecimalField(
        max_digits=10, decimal_places=4, default=0, help_text=PRICE_HELP
    )
    is_active = models.BooleanField(default=True)
    # Lower priority = tried first. The fake provider is seeded with priority 0
    # but is only selectable when settings.AI_FAKE_PROVIDER is on.
    priority = models.PositiveIntegerField(default=100)
    # D5 (Phase 5, ADR-010 decision 5): may this provider receive
    # personal-class data (mail, calendar, Home Assistant, sensitive-repo
    # reads)? Default False -- a cloud provider never qualifies by
    # accident. `seed_ai_defaults` creates only the local, no-network
    # providers with True; every other change goes through the audited
    # `manage.py set_provider_personal_data` (read-only in the admin).
    # `InferenceGateway.complete(..., personal_data=True)` selects ONLY
    # providers with this flag and fails closed when there are none.
    personal_data_allowed = models.BooleanField(default=False)
    # Phase 23 D1/D2 (ADR-023): the upstream hosts an OpenRouter row may use,
    # sent as `provider.only` with every chat/embedding request (the
    # no-retention part is always sent, `ai_core.upstreams`). While it is
    # empty the row never receives personal data, whatever the flag above
    # says. Read-only in the admin; changed only by the audited `manage.py
    # set_provider_upstreams`; the adapter re-checks the stored value.
    upstream_providers = models.JSONField(default=list, blank=True, help_text=UPSTREAMS_HELP)
    # Phase 23 D13 (ADR-023): the purposes this row may serve; empty = all.
    # `ai_core.purposes.serves` is the rule, applied by the gateway before any
    # ordering. Read-only in the admin; changed only by the audited `manage.py
    # set_provider_purposes`.
    allowed_purposes = models.JSONField(default=list, blank=True, help_text=PURPOSES_HELP)
    # Phase 6 A3 (ADR-003 amendment 2026-11-20): audio is metered like text.
    # STT is priced per second of input audio, TTS per million input
    # characters; both 0 for local providers (which therefore never trip a
    # budget). A provider-reported cost (OpenRouter `usage.cost`) wins over
    # these configured prices when the response carries one.
    price_per_audio_second = models.DecimalField(
        max_digits=12, decimal_places=8, default=0, help_text=PRICE_HELP
    )
    price_per_mchar = models.DecimalField(
        max_digits=10, decimal_places=4, default=0, help_text=PRICE_HELP
    )
    # Phase 19 D3 (ADR-023): does a call to this row leave the Mac? Backfilled
    # from data (fake rows and loopback `base_url` hosts are local, everything
    # else -- an empty `base_url` included -- is cloud), read-only in the
    # admin, changed only by the audited `manage.py set_provider_locality`.
    # `base_url` stays admin-editable, so every reader goes through
    # `ai_core.routing.effective_locality()`, which re-checks the host: a row
    # declared local whose host fails the loopback rule counts as cloud.
    locality = models.CharField(max_length=10, choices=Locality.choices, default=Locality.CLOUD)
    # Phase 19 D8 (ADR-023): the language a TTS row speaks (`tr`, `en`, ...;
    # speaches picks the Piper voice from the model id, so a local voice is
    # a row). Empty = multilingual or unknown: the voice catalogue offers
    # the row for every language. Backfilled from the model id (0024);
    # set by `seed_ai_defaults` on the voice rows it creates; owner-editable.
    tts_language = models.CharField(
        max_length=8,
        blank=True,
        default="",
        help_text="TTS rows only: the language this voice speaks (e.g. tr, en); "
        "empty = any language.",
    )
    # Phase 19 D3/D4 (ADR-023): worst-case prices for budget reservations.
    # A row is METERED when it is (effectively) cloud or priced; a metered
    # chat/embedding row needs a non-zero price or a ceiling, or it is
    # skipped for every purpose an active AIBudget covers. The estimate
    # price is max(configured price, ceiling) -- a ceiling matters for rows
    # configured at 0 that report their own cost (`openrouter/auto`).
    ceiling_input_price_per_mtok = models.DecimalField(
        max_digits=10, decimal_places=4, null=True, blank=True, help_text=CEILING_HELP
    )
    ceiling_output_price_per_mtok = models.DecimalField(
        max_digits=10, decimal_places=4, null=True, blank=True, help_text=CEILING_HELP
    )
    # The output cap an OpenAI-compatible row sends as `max_tokens` when the
    # caller sent none (null = the request is exactly as before: no cap, so
    # a metered row's worst case is unknown). Anthropic rows always send
    # their own default (1024) and ignore it.
    max_output_tokens = models.PositiveIntegerField(
        null=True, blank=True, help_text=MAX_OUTPUT_HELP
    )

    # Phase 19 D7 (ADR-023): image rows are priced per generated image; the
    # ceiling is the worst case a budget reservation prices (estimate =
    # max(price, ceiling) x n). A metered image row with neither never
    # serves a budgeted purpose (`image.generate` is covered by the `image`
    # budget).
    price_per_image = models.DecimalField(
        max_digits=10, decimal_places=4, default=0, help_text=PRICE_HELP
    )
    ceiling_price_per_image = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        null=True,
        blank=True,
        help_text=(
            "Worst-case USD per generated image used for budget reservations "
            "(estimate = max(price, ceiling)); verify against the provider's current price list."
        ),
    )

    # Phase 7b D5/D6 (ADR-027 decision 3): may this row receive IMAGE INPUTS?
    # `supports_vision` (chat rows): `complete(..., images=...)` selects only
    # these rows. `supports_image_reference` (image rows):
    # `generate_image(..., reference_image=...)` selects only these rows.
    # Default False -- every real row starts off; turning one on is an owner
    # step (the owner checks the model really accepts images). Read-only in
    # the admin; changed only by the audited `manage.py
    # set_provider_image_inputs`. The fake rows (`fake-local`,
    # `fake-image-local`) are flagged by `seed_ai_defaults` and the 0025 data
    # step (in-process: nothing can leak).
    supports_vision = models.BooleanField(default=False, help_text=VISION_HELP)
    supports_image_reference = models.BooleanField(default=False, help_text=REFERENCE_HELP)

    class Meta:
        ordering = ["priority", "name"]

    @property
    def is_priced(self):
        """True when any configured price is non-zero (budget relevance)."""
        return any(
            price > 0
            for price in (
                self.input_price_per_mtok,
                self.output_price_per_mtok,
                self.price_per_audio_second,
                self.price_per_mchar,
                self.price_per_image,
            )
        )

    def __str__(self):
        return f"{self.name} ({self.model_id})"


class ModelTier(TimestampedModel):
    """Model-tier routing skeleton (phase 0, MASTER_PLAN §J).

    Maps a provider into a named cost/capability tier (cheap/mid/strong).
    Which purpose uses which tier lives in `settings.AI_PURPOSE_TIERS`
    (purpose -> tier name) — deliberately a settings dict, not a table,
    until it needs runtime editing (phase-0 brief §4). With no tier rows
    and an empty map, the gateway behaves exactly as before: priority
    order, `routing_reason` recorded as priority/fallback/only_provider.
    """

    class Tier(models.TextChoices):
        CHEAP = "cheap"
        MID = "mid"
        STRONG = "strong"

    tier = models.CharField(max_length=10, choices=Tier.choices)
    provider = models.ForeignKey(ModelProvider, on_delete=models.CASCADE, related_name="tiers")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tier", "provider"], name="unique_tier_provider")
        ]
        ordering = ["tier", "provider__priority", "provider__name"]

    def __str__(self):
        return f"{self.tier}: {self.provider.name}"


class AIBudget(TimestampedModel):
    """A spending cap enforced by the gateway BEFORE provider selection
    (Phase 6 A3, ADR-003 amendment 2026-11-20).

    Covers the purposes listed in `purposes` -- or, with `["*"]` (Phase 23
    D3, the `total_monthly` row), every gateway call; `ai_core.budgets.covers`
    is the one rule. Each limit is optional (null =
    no cap for that window): `daily_limit_usd` (calendar day,
    `settings.TIME_ZONE`), `monthly_limit_usd` (calendar month) and
    `session_limit_usd` (all calls a caller tagged with the same
    `budget_session`, e.g. one voice session). Spend is the sum of
    `ModelUsage.estimated_cost` over the covered purposes -- install-wide,
    since Friday has one owner. A refused call is itself a `ModelUsage` row
    (`error_type="budget_exceeded"`, cost 0). Owner-editable in the admin;
    `seed_ai_defaults` creates the `audio` budget once and never overwrites
    an owner's edit."""

    name = models.CharField(max_length=50, unique=True)
    purposes = models.JSONField(default=list)
    daily_limit_usd = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    monthly_limit_usd = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    session_limit_usd = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class PromptTemplate(TimestampedModel):
    name = models.CharField(max_length=100, unique=True)
    purpose = models.CharField(max_length=50, blank=True, default="")
    active_version = models.ForeignKey(
        "ai_core.PromptVersion",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    def __str__(self):
        return self.name


class PromptVersion(TimestampedModel):
    """Immutable-by-discipline prompt content. Never edit a version in place —
    create the next version and repoint `active_version` instead."""

    template = models.ForeignKey(PromptTemplate, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    content = models.TextField()
    model_params = models.JSONField(default=dict, blank=True)
    changelog = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["template", "version"], name="unique_prompt_template_version"
            )
        ]
        ordering = ["template", "-version"]

    def __str__(self):
        return f"{self.template.name} v{self.version}"


class ModelUsage(TimestampedModel):
    """One row per provider ATTEMPT (ADR-003 amendment 2026-11-20, ADR-023):
    every adapter request -- each retry, each fallback -- is its own row, and
    every gateway call has exactly one FINAL row (`is_final=True`): the
    served attempt or, on total failure, the last attempt; a budget refusal
    and a no-provider failure are one final row each. All rows of one
    gateway call share `call_id`; `attempt` numbers them from 1. This is the
    cost/observability backbone (ADR-003); no gateway execution path may
    skip it.

    Readers split by question: "how many calls / how many failed" counts
    final rows only; "what did it cost / how many tokens" sums every row
    (a failed attempt's cost is real spend). Rows written before the field
    existed are final (`is_final=True`, `attempt=1`, `call_id` null).

    `provider` is nullable so the guarantee also holds when no provider is
    available at all (error_type="no_provider").

    Phase 19 D4: a metered attempt's row is first written `in_flight` at its
    reserved worst-case estimate (`context_report["reserved_estimate_usd"]`)
    and then closed with the real outcome; one abandoned by a lost worker
    becomes `lost` (estimate kept). `reservation_unavailable` is a final
    row for a call whose metered candidates could not be reserved.
    """

    workspace = models.ForeignKey(
        "workspaces.Workspace", null=True, blank=True, on_delete=models.SET_NULL
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    provider = models.ForeignKey(ModelProvider, null=True, blank=True, on_delete=models.PROTECT)
    prompt_version = models.ForeignKey(
        PromptVersion, null=True, blank=True, on_delete=models.SET_NULL
    )
    purpose = models.CharField(max_length=50)
    request_id = models.CharField(max_length=64, blank=True, default="")
    backend = models.CharField(max_length=30, default="in_process")
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(default=0)
    success = models.BooleanField(default=False)
    error_type = models.CharField(max_length=50, blank=True, default="")
    # Why THIS provider served the call (phase 0, §J/§L auditability):
    # "tier:<name>" | "priority" | "fallback:<n>" | "only_provider" |
    # "pinned" | "route:<lang>" | "chain:<i>" | "hint:<kind>" (Phase 19 D6);
    # "personal_data_required" on a no-provider failure caused by the D5
    # personal-data filter (Phase 5), "local_only_required" on one caused by
    # the Phase 19 L3 local-only rule; "vision_required" /
    # "image_reference_required" (Phase 7b D5/D6) on one caused by the
    # image-input filters; "all_cooling" when every candidate cools. External-CLI rows
    # (`record_external_usage`) carry the harness agent's routing reason
    # instead: "policy:default" | "owner_selected" | "policy:cross_vendor".
    # Empty for rows predating the field and for other no-provider failures.
    routing_reason = models.CharField(max_length=50, blank=True, default="")
    estimated_cost = models.DecimalField(max_digits=12, decimal_places=6, default=0)
    context_report = models.JSONField(default=dict, blank=True)
    # Phase 19 D2: one gateway call = one `call_id` (null on rows written
    # before Phase 19); `attempt` is this row's position in the call (1 =
    # first adapter request); `is_final` marks the call's one final row --
    # the row `GatewayResult.usage`, `on_usage` and `Message.model_usage`
    # see. It alone carries `context_report["attempts"]` (the summary) and
    # `context_report["compression"]`.
    call_id = models.UUIDField(null=True, blank=True, db_index=True)
    attempt = models.PositiveSmallIntegerField(default=1)
    is_final = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["workspace", "created_at"]),
            models.Index(fields=["purpose", "created_at"]),
        ]

    def __str__(self):
        return f"{self.purpose} ({self.provider or 'no-provider'})"

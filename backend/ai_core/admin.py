from django.contrib import admin

from ai_core.models import (
    AIBudget,
    ModelProvider,
    ModelTier,
    ModelUsage,
    PromptTemplate,
    PromptVersion,
)


@admin.register(AIBudget)
class AIBudgetAdmin(admin.ModelAdmin):
    """Owner-editable spending caps (Phase 6 A3). Enforced by the gateway
    before provider selection; a refusal is a `budget_exceeded` usage row."""

    list_display = [
        "name",
        "purposes",
        "daily_limit_usd",
        "monthly_limit_usd",
        "session_limit_usd",
        "is_active",
    ]
    list_filter = ["is_active"]


@admin.register(ModelTier)
class ModelTierAdmin(admin.ModelAdmin):
    list_display = ["tier", "provider"]
    list_filter = ["tier"]


@admin.register(ModelProvider)
class ModelProviderAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "provider_type",
        "capability",
        "dimension",
        "model_id",
        "priority",
        "is_active",
        "personal_data_allowed",
        "locality",
        "input_price_per_mtok",
        "output_price_per_mtok",
        "price_per_audio_second",
        "price_per_mchar",
        # Phase 19 D3/D4: owner-editable worst-case prices and output cap
        # (help text: verify against the provider's current price list).
        "ceiling_input_price_per_mtok",
        "ceiling_output_price_per_mtok",
        "max_output_tokens",
    ]
    list_filter = [
        "provider_type",
        "capability",
        "is_active",
        "personal_data_allowed",
        "locality",
    ]
    search_fields = ["name", "model_id"]
    # D5: changed only by the audited `manage.py set_provider_personal_data`
    # (or set once by `seed_ai_defaults` for local providers) -- never by an
    # unaudited admin form save. Phase 19 D3: `locality` likewise, only by
    # the audited `manage.py set_provider_locality`.
    readonly_fields = ["personal_data_allowed", "locality"]


class PromptVersionInline(admin.TabularInline):
    model = PromptVersion
    extra = 0
    fields = ["version", "content", "model_params", "changelog", "created_at"]
    readonly_fields = ["created_at"]


@admin.register(PromptTemplate)
class PromptTemplateAdmin(admin.ModelAdmin):
    list_display = ["name", "purpose", "active_version"]
    search_fields = ["name", "purpose"]
    inlines = [PromptVersionInline]


@admin.register(PromptVersion)
class PromptVersionAdmin(admin.ModelAdmin):
    """Prompt discipline: never edit a live version's content in place — add a
    new version and repoint active_version (see docs/prompts conventions)."""

    list_display = ["template", "version", "changelog", "created_at"]
    list_filter = ["template"]
    ordering = ["template", "-version"]


@admin.register(ModelUsage)
class ModelUsageAdmin(admin.ModelAdmin):
    """Fully read-only: usage is accounting data, never edited by hand."""

    list_display = [
        "created_at",
        "workspace",
        "user",
        "purpose",
        "provider",
        "input_tokens",
        "output_tokens",
        "estimated_cost",
        "success",
        "error_type",
        "attempt",
        "is_final",
    ]
    list_filter = ["purpose", "success", "is_final", "provider", "backend"]
    search_fields = ["purpose", "request_id", "error_type"]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

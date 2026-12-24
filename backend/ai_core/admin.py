from django import forms
from django.contrib import admin

from ai_core import pools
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


class ModelProviderForm(forms.ModelForm):
    """Phase 19 D6: a slot-0 key env var NAME typed in the admin must pass
    the key-pool name rule (`ai_core.pools.name_error`), so the admin can no
    more point a row at an unrelated secret than `set_provider_key_pool`
    can. Only a changed name is checked (an existing row keeps saving)."""

    class Meta:
        model = ModelProvider
        # The admin's own field list overrides this (modelform_factory).
        fields = ["api_key_env_var"]

    def clean_api_key_env_var(self):
        name = self.cleaned_data.get("api_key_env_var") or ""
        if name and name != (self.initial.get("api_key_env_var") or ""):
            problem = pools.name_error(name)
            if problem:
                raise forms.ValidationError(f"Key env var name refused: {problem}.")
        return name


@admin.register(ModelProvider)
class ModelProviderAdmin(admin.ModelAdmin):
    form = ModelProviderForm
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
        # Phase 19 D7: per-image price and ceiling (image rows).
        "price_per_image",
        "ceiling_price_per_image",
        # Phase 19 D8: the language a TTS row speaks (voice catalogue).
        "tts_language",
        # Phase 7b D5/D6: image inputs (read-only below).
        "supports_vision",
        "supports_image_reference",
        # Phase 23 D1: the upstream hosts of an OpenRouter row (read-only).
        "upstream_providers",
        # Phase 23 D13: the only purposes the row may serve (read-only).
        "allowed_purposes",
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
    # Phase 19 D6: `api_key_env_vars` (key pool names) only by the audited
    # `manage.py set_provider_key_pool`.
    # Phase 7b D5/D6 (ADR-027 decision 3): `supports_vision` and
    # `supports_image_reference` only by the audited
    # `manage.py set_provider_image_inputs`.
    # Phase 23 D1: `upstream_providers` only by the audited
    # `manage.py set_provider_upstreams`.
    # Phase 23 D13: `allowed_purposes` only by the audited
    # `manage.py set_provider_purposes`.
    readonly_fields = [
        "personal_data_allowed",
        "locality",
        "api_key_env_vars",
        "supports_vision",
        "supports_image_reference",
        "upstream_providers",
        "allowed_purposes",
    ]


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

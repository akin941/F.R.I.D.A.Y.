from core.exceptions import FridayError

# Why OpenRouter did not answer, where the error type alone does not say
# (Phase 23). Closed codes; the provider's own words are never passed on.
NO_CREDIT = "no_credit"  # 402: no balance, or the key's own limit is spent
KEY_LIMIT = "key_limit"  # 403: the key's own limit is spent
NO_ROUTE = "no_route"  # no server of the model matches the no-retention filter
UPSTREAM_TROUBLE = "upstream_trouble"  # the model's server failed or is overloaded
REASONS = frozenset({NO_CREDIT, KEY_LIMIT, NO_ROUTE, UPSTREAM_TROUBLE})

# The answer's limit was spent before the first word (Phase 23).
EMPTY_ANSWER = "empty_answer"
# The Mac's own model declined, or its guardrails stopped it (Phase 23 D13).
REFUSED = "refused"


class GatewayError(FridayError):
    """Raised when a gateway call ultimately fails. `error_type` is a short,
    secret-safe string (provider_error, timeout, rate_limit, auth_error,
    client_disconnect, no_provider, empty_answer, refused, unknown). `reason` is one of
    `REASONS` or "".

    `retryable` classifies whether the *caller* (e.g. a background job) may
    reasonably retry the whole call: timeouts, 5xx, rate limits and
    `no_provider` are retryable; auth/permanent-4xx errors and unclassified
    failures are not. It reflects the underlying `AdapterError.retryable`
    when one is available and defaults to `False` otherwise — a safe default,
    since an unknown failure should not be assumed transient.
    """

    def __init__(self, error_type, message="", *, retryable=False, reason=""):
        self.error_type = error_type
        self.retryable = retryable
        self.reason = reason
        super().__init__(message or error_type)


class BudgetExceeded(GatewayError):
    """A configured `AIBudget` cap refused the call before any provider was
    selected (Phase 6 A3). Not retryable: the window must roll over or the
    owner must raise the cap. `budget`/`window` name which cap tripped
    (`"daily"`, `"monthly"` or `"session"`) -- no amounts, no content."""

    def __init__(self, budget="", window=""):
        self.budget = budget
        self.window = window
        super().__init__(
            "budget_exceeded", f"AI budget {budget!r} ({window}) exhausted", retryable=False
        )


class NoProviderAvailable(GatewayError):
    """No eligible provider row. `routing_reason` (Phase 7b D5, ADR-027
    decision 3) is the same value as the call's final `no_provider` row's
    `routing_reason` -- `all_cooling`, `vision_required`,
    `image_reference_required`, `local_only_required`,
    `personal_data_required` or "" -- so callers can tell why without
    reading rows. Default "": every other raise is unchanged."""

    def __init__(self, message="No active LLM provider is available", *, routing_reason=""):
        self.routing_reason = routing_reason or ""
        # No provider configured/active is itself a transient operational
        # state (a provider may become active moments later) — retryable.
        super().__init__("no_provider", message, retryable=True)

"""What a model behind OpenRouter needs in a request (Phase 23, ADR-023).

The Claude 5 models think before they answer unless told otherwise. The
thinking is billed as output and counts towards `max_tokens`, so a small limit
can be spent before the first word. They also refuse sampling parameters.

- Haiku 5.5 is the quick everyday row: thinking off, so the caller's limit is
  the answer's limit.
- Sonnet 5.6 cannot turn it off (`enabled: false` is a 400): effort `low`, and
  `headroom` on top of the caller's limit, which means visible text. A thinking
  budget is refused as well, so `effort` is the only dial.

`output_cap()` is the one place that turns a caller's or a row's limit into the
request's `max_tokens`; the adapter sends it and the budget reservation prices
it, so a reservation can never be below what the request permits.

Only rows that point at OpenRouter have a profile. Pure: no database access.
Sources, read 2026-12-24: platform.claude.com model pages and the Sonnet 5.6
migration guide; OpenRouter's public model list (`reasoning`,
`supported_parameters`).
"""

from dataclasses import dataclass, field

from ai_core import upstreams


@dataclass(frozen=True)
class Profile:
    # OpenRouter's `reasoning` object, sent as it is.
    reasoning: dict = field(default_factory=dict)
    # Output tokens added for the thinking.
    headroom: int = 0
    # The model's own output limit.
    max_output_tokens: int = 128_000

    def output_cap(self, limit):
        """The request's `max_tokens` for a limit on the visible text."""
        return min(int(limit) + self.headroom, self.max_output_tokens)


PROFILES = {
    "anthropic/claude-haiku-5.5": Profile(reasoning={"enabled": False}),
    "anthropic/claude-sonnet-5.6": Profile(reasoning={"effort": "low"}, headroom=2048),
}


def profile_of(provider):
    """This row's profile, or None: another host, or a model without one."""
    if not upstreams.is_openrouter(provider):
        return None
    # `vendor/model:variant` is the same model.
    model = str(getattr(provider, "model_id", "") or "").strip().lower().partition(":")[0]
    return PROFILES.get(model)

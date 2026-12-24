"""The Workshop's gateway rows (Phase 7 brief D5/D6): the three prompt
templates with their version 1 and the `workshop` AIBudget row.

Created by the pack's data migrations `0002_prompts_and_budget` and
`0005_build_from_image` (Phase 7b D9: the fourth prompt, the purpose
appended to an existing budget row) and, when the owner deleted one,
re-created by `manage.py workshop_seed` -- both through `ensure()`'s rules:
create what is missing, never change an existing row (an owner's edit in
the admin wins). The migrations keep their own copies of the table below (a
migration must not change when this module does); a test keeps their union
equal to it. The prompt texts are the pack's `prompts/<name>.md`.
"""

from decimal import Decimal, InvalidOperation
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
BUDGET_NAME = "workshop"
PURPOSES = (
    "workshop.classify",
    "workshop.change",
    "workshop.build",
    # Phase 7b D9: a new build from one picture (migration 0005 appends it to
    # an existing `workshop` budget row).
    "workshop.build_from_image",
)

# name -> (purpose, model_params). An explicit output cap per purpose (the
# brief's D5 table): without one a call falls back to a row's 4 096-token
# cap (truncated builds) or has no known worst case.
PROMPTS = {
    "friday_workshop_classify": ("workshop.classify", {"max_tokens": 64, "temperature": 0}),
    "friday_workshop_change": ("workshop.change", {"max_tokens": 8000, "temperature": 0.2}),
    "friday_workshop_build": ("workshop.build", {"max_tokens": 24000, "temperature": 0.2}),
    "friday_workshop_build_from_image": (
        "workshop.build_from_image",
        {"max_tokens": 24000, "temperature": 0.2},
    ),
}
# The changelog of a version 1 created by a later migration (default: 0002's).
CHANGELOGS = {"friday_workshop_build_from_image": "Initial version (Phase 7b branch 3)."}
PROMPT_FOR_PURPOSE = {purpose: name for name, (purpose, _params) in PROMPTS.items()}


def prompt_text(name):
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def usd(raw, default):
    """A settings value as a non-negative Decimal; None for "no limit"."""
    if raw in (None, ""):
        return None
    try:
        amount = Decimal(str(raw))
    except InvalidOperation:
        return Decimal(default)
    if not amount.is_finite() or amount < 0:
        return Decimal(default)
    return amount


def budget_defaults(settings):
    return {
        "purposes": list(PURPOSES),
        "monthly_limit_usd": usd(getattr(settings, "AI_BUDGET_WORKSHOP_MONTHLY_USD", "15"), "15"),
        "daily_limit_usd": usd(getattr(settings, "AI_BUDGET_WORKSHOP_DAILY_USD", "3"), "3"),
        "session_limit_usd": usd(getattr(settings, "WORKSHOP_BUILD_CAP_USD", "1.50"), "1.50"),
    }


def ensure(prompt_template, prompt_version, ai_budget, settings):
    """Create the missing rows (model classes passed in, so the migration
    can hand over its historical models). Returns the names created."""
    created = []
    for name, (purpose, params) in PROMPTS.items():
        template, made = prompt_template.objects.get_or_create(
            name=name, defaults={"purpose": purpose}
        )
        version, made_version = prompt_version.objects.get_or_create(
            template=template,
            version=1,
            defaults={
                "content": prompt_text(name),
                "model_params": dict(params),
                "changelog": CHANGELOGS.get(name, "Initial version (Phase 7 branch 2a)."),
            },
        )
        if template.active_version_id is None:
            template.active_version = version
            template.save(update_fields=["active_version"])
        if made or made_version:
            created.append(name)
    _budget, made = ai_budget.objects.get_or_create(
        name=BUDGET_NAME, defaults=budget_defaults(settings)
    )
    if made:
        created.append(BUDGET_NAME)
    return created

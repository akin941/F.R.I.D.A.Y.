"""The `workshop_pack` preflight rows (Phase 7 brief D13), registered with
the kernel's `ops.extensions` from `WorkshopConfig.ready()`. State only: no
network, no model call, nothing written.

Branch 1 rows: `workshop_pack` (installed, the three purposes tiered, the
caps within their hard ceilings), `workshop_beat` (the retention task on
the worker beat), `workshop_validator` (the self-test: the golden spec
passes, a `NaN` fixture and a cycle fixture fail) and `workshop_calls` (no
call `running` longer than WORKSHOP_CALL_TIMEOUT_S, else WARN). Branch 2a
folds its items into `workshop_pack` (the brief's D13 lists them under that
check): the three prompt templates with active versions (else FAIL), the
`workshop` budget row active (else WARN), and per purpose the candidates
the gateway's selection would try (WARN when none of their one-attempt
worst cases fits WORKSHOP_BUILD_CAP_USD); it adds the sweep to the beat
row. Branch 2b adds the tessellator self-test `workshop_geometry` (the
golden spec's triangle count and STL byte length).

Phase 7b branch 3 (brief D15): `workshop_pack` also FAILs without the
build-from-image prompt (it is in `seed.PROMPTS`), WARNs when the
`workshop` budget row does not list `workshop.build_from_image`, and notes
the vision availability per class (WARN when pictures were uploaded but no
vision row exists for either class). New rows: `workshop_sanitizer` (a
`sanitize_input` self-test on a built-in PNG with a `tEXt` chunk and a
JPEG with an `APP1` segment: FAIL if anything of either survives) and
`workshop_vision_usage` (the go/no-go count: zero `ModelUsage` rows with a
`vision` block on a provider without `supports_vision`, zero
`image.generate` rows with a `reference_image` block on a provider without
`supports_image_reference` -- FAIL otherwise).

Phase 7b branch 5 (brief D15): `workshop_pack` also notes the studio
finish's availability per class (an image row that takes a reference
picture; detail only).
"""

import math
import struct
import zlib
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.modules.workshop import spec as spec_module
from ops import extensions
from ops import preflight as ops_preflight
from ops.preflight import FAIL, PASS, WARN, CheckResult

CHECK_NAME = "workshop_pack"
PURPOSES = (
    "workshop.classify",
    "workshop.change",
    "workshop.build",
    "workshop.build_from_image",
)
BUILD_FROM_IMAGE = "workshop.build_from_image"
BEAT_TASKS = ("workshop.tasks.retention", "workshop.tasks.sweep_calls")

# The validator self-test's fixtures: one gear pair on a plate (passes), the
# same spec with a NaN and with a parent cycle (both must fail).
GOLDEN_SPEC = {
    "schema": spec_module.SCHEMA,
    "title": "Preflight dişli çifti",
    "units": "mm",
    "parts": [
        {
            "id": "base_plate",
            "kind": "box",
            "params": {"x": 120, "y": 80, "z": 4},
            "parent": None,
            "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "material": "brass",
            "label": {"text": "Taban", "anchor": "top"},
            "animation": None,
        },
        {
            "id": "gear_a",
            "kind": "gear",
            "params": {"teeth": 24, "module": 1.5, "thickness": 4, "bore_radius": 2},
            "parent": "base_plate",
            "transform": {"position": [-20, 0, 4], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            "material": "steel",
            "label": None,
            "animation": {"kind": "rotate", "axis": "z", "rpm": 6},
        },
        {
            "id": "gear_b",
            "kind": "gear",
            "params": {"teeth": 12, "module": 1.5, "thickness": 4},
            "parent": "base_plate",
            "transform": {"position": [7, 0, 4], "rotation": [0, 0, 15], "scale": [1, 1, 1]},
            "material": "steel",
            "label": None,
            "animation": {"kind": "rotate", "axis": "z", "rpm": -12},
        },
    ],
}
GOLDEN_TRIANGLES = 12 + 8 * 16 * 24 + 4 * 16 * 12

_CAP_RANGES = (
    ("WORKSHOP_BUILD_CAP_USD", 0.01, 10),
    ("WORKSHOP_DAILY_CAP_USD", 0.01, 50),
    ("WORKSHOP_CALL_TIMEOUT_S", 120, 900),
    ("WORKSHOP_CALLS_PER_DAY", 1, 500),
    ("WORKSHOP_MAX_PARTS", 1, 500),
    ("WORKSHOP_MAX_TRIANGLES", 1000, 500_000),
    ("WORKSHOP_MAX_PROMPT_CHARS", 100, 8000),
)


def _pack_row():
    tiers = getattr(settings, "AI_PURPOSE_TIERS", {})
    untiered = [purpose for purpose in PURPOSES if purpose not in tiers]
    if untiered:
        return CheckResult(CHECK_NAME, FAIL, "untiered purpose(s): " + ", ".join(untiered))
    for name, low, high in _CAP_RANGES:
        value = getattr(settings, name)
        if not (math.isfinite(value) and low <= value <= high):
            return CheckResult(CHECK_NAME, FAIL, f"{name} outside {low}..{high}")
    status, notes = _gateway_state()
    if status == FAIL:
        return CheckResult(CHECK_NAME, FAIL, "; ".join(notes))
    detail = (
        f"installed; caps: build {settings.WORKSHOP_BUILD_CAP_USD} USD, "
        f"day {settings.WORKSHOP_DAILY_CAP_USD} USD, {settings.WORKSHOP_CALLS_PER_DAY} calls/day"
    )
    return CheckResult(CHECK_NAME, status, "; ".join([detail, *notes, _voice_route_note()]))


def _voice_route_note():
    """Phase 7b D15: the voice route is registered iff WORKSHOP_VOICE_ROUTE
    (detail only, never a status)."""
    from apps.modules.workshop.voice_route import ROUTE_NAME
    from assistant.extensions import get_wake_route

    registered = get_wake_route(ROUTE_NAME) is not None
    if settings.WORKSHOP_VOICE_ROUTE:
        return "voice route: on" if registered else "voice route: NOT registered"
    return "voice route: off" if not registered else "voice route: registered while off"


# --- branch 2a: prompts, the budget row, the gateway's candidates ------------------


def _gateway_state():
    """`(status, notes)`: FAIL for a missing prompt, WARN for a missing or
    inactive budget row or a purpose none of whose candidates fits the
    build cap; candidates that would be skipped are listed as detail only."""
    from ai_core import budgets
    from ai_core.models import AIBudget, PromptTemplate
    from apps.modules.workshop import seed

    missing = [
        name
        for name in seed.PROMPTS
        if not PromptTemplate.objects.filter(name=name, active_version__isnull=False).exists()
    ]
    if missing:
        return FAIL, ["prompt(s) missing or without an active version: " + ", ".join(missing)]
    status, notes = PASS, []
    budget = AIBudget.objects.filter(name=seed.BUDGET_NAME, is_active=True).first()
    if budget is None:
        status = WARN
        notes.append(
            "the workshop budget row is missing or inactive: the gateway caps are gone; "
            "only the pack's own caps hold (manage.py workshop_seed re-creates it)"
        )
    elif not budgets.covers(budget, BUILD_FROM_IMAGE):
        status = WARN
        notes.append(
            f"the workshop budget row does not cover {BUILD_FROM_IMAGE}: picture builds "
            "are bounded by the pack's own caps only"
        )
    vision_status, vision_note = _vision_state()
    notes.append(vision_note)
    notes.append(_finish_note())
    if vision_status == WARN:
        status = WARN
    for purpose in ("workshop.build", "workshop.change"):
        fits, skipped = candidate_estimates(purpose)
        if skipped:
            notes.append(f"{purpose} would skip: " + ", ".join(skipped))
        if fits is False:
            status = WARN
            notes.append(
                f"{purpose}: every call would be refused workshop_call_over_cap; "
                "set real prices or raise the cap"
            )
    return status, notes


def _vision_state():
    """Phase 7b D15: whether a picture build could run per class (detail);
    WARN when the owner has uploaded pictures but no vision row exists for
    either class. A selection probe only: no model call, no row."""
    from apps.modules.workshop.models import WorkshopReference
    from apps.modules.workshop.views import vision_availability

    flags = vision_availability()
    word = {True: "yes", False: "no"}
    note = f"vision: local {word[bool(flags['local'])]}, any {word[bool(flags['any'])]}"
    if not (flags["local"] or flags["any"]) and WorkshopReference.objects.exists():
        return WARN, note + " (pictures were uploaded but no provider row can see them)"
    return PASS, note


def _finish_note():
    """Phase 7b D15 (branch 5): whether a studio finish's card could be
    served per class -- an image row that takes a reference picture.
    Detail only (the finish is refused `workshop_finish_unavailable` up
    front, with nothing stored). A selection probe: no model call, no row."""
    from apps.modules.workshop.finish import provider_available

    word = {True: "yes", False: "no"}
    local = word[bool(provider_available("local"))]
    cloud = word[bool(provider_available("any"))]
    return f"finish: local {local}, any {cloud}"


def candidate_estimates(purpose):
    """For `purpose`, the candidates the gateway's selection would try (the
    read-only selection `media.services` uses, cooldowns off) and each one's
    worst-case reservation of one attempt (D5). Returns `(fits, skipped)`:
    `fits` is True when one of them is <= WORKSHOP_BUILD_CAP_USD, False when
    none is, None when there is no candidate (the kernel's provider rows say
    so); `skipped` names the candidates that would not fit."""
    from decimal import Decimal

    from ai_core import budgets, metering
    from ai_core.gateway import InferenceGateway
    from ai_core.models import ModelProvider, PromptTemplate
    from apps.modules.workshop import seed

    template = (
        PromptTemplate.objects.select_related("active_version")
        .filter(name=seed.PROMPT_FOR_PURPOSE[purpose])
        .first()
    )
    version = template.active_version if template else None
    params = dict(version.model_params) if version else {}
    texts = [version.content if version else "", "x" * int(settings.WORKSHOP_MAX_PROMPT_CHARS)]
    if purpose == "workshop.change":
        texts.append("x" * int(settings.WORKSHOP_MAX_SPEC_BYTES))
    input_tokens = metering.estimate_tokens(texts) + 64
    capability = ModelProvider.Capability.CHAT
    skip = None
    if budgets.budgets_for(purpose):

        def skip(provider):
            return metering.unbudgetable_reason(provider, capability=capability, params=params)

    rows = InferenceGateway()._select_providers(
        capability=capability,
        purpose=purpose,
        personal_data=False,
        local_only=False,
        skip_reason=skip,
        apply_cooldown=False,
    )
    if not rows:
        return None, []
    cap = Decimal(str(settings.WORKSHOP_BUILD_CAP_USD))
    fits, skipped = False, []
    for row in rows:
        estimate = Decimal("0")
        if metering.is_metered(row):
            estimate = metering.token_estimate(
                row, capability=capability, input_tokens=input_tokens, params=params
            )
        if estimate <= cap:
            fits = True
        else:
            skipped.append(f"{row.name} ({estimate} USD)")
    return fits, skipped


def _beat_row():
    schedules, _tasks = ops_preflight.beat_schedules()
    worker = {entry["task"] for entry in (schedules.get("worker") or {}).values()}
    missing = [task for task in BEAT_TASKS if task not in worker]
    if missing:
        return CheckResult("workshop_beat", FAIL, "not on the worker beat: " + ", ".join(missing))
    return CheckResult("workshop_beat", PASS, ", ".join(BEAT_TASKS))


def _fails(spec):
    try:
        spec_module.validate_spec(spec)
    except spec_module.SpecError:
        return True
    return False


def _validator_row():
    import copy

    try:
        golden = spec_module.validate_spec(GOLDEN_SPEC)
    except spec_module.SpecError as exc:
        return CheckResult("workshop_validator", FAIL, f"golden spec refused ({exc.reason})")
    if spec_module.spec_triangles(golden) != GOLDEN_TRIANGLES:
        return CheckResult("workshop_validator", FAIL, "golden triangle count differs")
    nan = copy.deepcopy(GOLDEN_SPEC)
    nan["parts"][0]["params"]["x"] = float("nan")
    cycle = copy.deepcopy(GOLDEN_SPEC)
    cycle["parts"][0]["parent"] = "gear_a"
    if not _fails(nan) or not _fails(cycle):
        return CheckResult("workshop_validator", FAIL, "a hostile fixture was accepted")
    return CheckResult(
        "workshop_validator", PASS, f"golden spec {GOLDEN_TRIANGLES} triangles; NaN, cycle refused"
    )


def _geometry_row():
    # Branch 2b: the tessellator self-test (golden triangle count, STL size).
    from apps.modules.workshop import geometry
    from apps.modules.workshop.geometry.stl import HEADER, stl_size, write_stl

    golden = spec_module.validate_spec(GOLDEN_SPEC)
    triangles = sum(mesh.triangle_count for mesh in geometry.tessellate(golden))
    data = write_stl(golden)
    if triangles != GOLDEN_TRIANGLES or len(data) != stl_size(GOLDEN_TRIANGLES):
        return CheckResult("workshop_geometry", FAIL, "golden mesh or STL size differs")
    if data[:80] != HEADER:
        return CheckResult("workshop_geometry", FAIL, "STL header differs")
    return CheckResult(
        "workshop_geometry",
        PASS,
        f"tessellator v{geometry.GEOMETRY_VERSION}: golden {triangles} triangles, "
        f"STL {len(data)} bytes",
    )


# --- Phase 7b branch 3: the sanitiser self-test and the vision counting row ------


def _png_chunk(kind, body):
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    )


def _jpeg_segment(marker, body):
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


# A 32 x 32 grey PNG carrying a `tEXt` chunk, and a 32 x 32 baseline JPEG
# skeleton carrying an EXIF `APP1` segment (structure only: no pixel is
# ever decoded, by the sanitiser or here).
SECRET = b"GPS 41.0082N 28.9784E"


def selftest_png():
    from ai_core import images

    base = images.make_png(32, 32, (90, 90, 90))
    return base[:-12] + _png_chunk(b"tEXt", b"Comment\x00" + SECRET) + base[-12:]


def selftest_jpeg():
    return (
        b"\xff\xd8"
        + _jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
        + _jpeg_segment(0xE1, b"Exif\x00\x00MM\x00*\x00\x00\x00\x08" + SECRET)
        + _jpeg_segment(0xDB, b"\x00" + bytes(range(1, 65)))
        + _jpeg_segment(0xC0, b"\x08\x00\x20\x00\x20\x01\x01\x11\x00")
        + _jpeg_segment(0xC4, b"\x00\x01" + b"\x00" * 15 + b"\x00")
        + _jpeg_segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
        + b"\x00\x12\x34\x56"
        + b"\xff\xd9"
    )


def _sanitizer_row():
    from ai_core import images

    survivors = []
    for name, raw, marker in (
        ("png", selftest_png(), b"tEXt"),
        ("jpeg", selftest_jpeg(), b"Exif"),
    ):
        try:
            clean, _info = images.sanitize_input(raw)
        except images.InvalidImage as exc:
            return CheckResult("workshop_sanitizer", FAIL, f"{name} fixture refused ({exc.reason})")
        if SECRET in clean or marker in clean:
            survivors.append(name)
    if survivors:
        return CheckResult(
            "workshop_sanitizer", FAIL, "metadata survived in: " + ", ".join(survivors)
        )
    return CheckResult("workshop_sanitizer", PASS, "PNG tEXt and JPEG APP1 removed")


def _vision_usage_row():
    from ai_core.models import ModelUsage

    seen = ModelUsage.objects.filter(
        context_report__has_key="vision",
        provider__isnull=False,
        provider__supports_vision=False,
    ).count()
    referenced = ModelUsage.objects.filter(
        purpose="image.generate",
        context_report__has_key="reference_image",
        provider__isnull=False,
        provider__supports_image_reference=False,
    ).count()
    if seen or referenced:
        return CheckResult(
            "workshop_vision_usage",
            FAIL,
            f"{seen} vision row(s) on a provider without supports_vision, "
            f"{referenced} reference row(s) on a provider without supports_image_reference",
        )
    return CheckResult(
        "workshop_vision_usage", PASS, "every picture went only to a row flagged for it"
    )


def _calls_row():
    from apps.modules.workshop.models import WorkshopCall

    cutoff = timezone.now() - timedelta(seconds=int(settings.WORKSHOP_CALL_TIMEOUT_S))
    stuck = WorkshopCall.objects.filter(
        status=WorkshopCall.Status.RUNNING, started_at__lt=cutoff
    ).count()
    if stuck:
        return CheckResult(
            "workshop_calls",
            WARN,
            f"{stuck} call(s) running longer than {settings.WORKSHOP_CALL_TIMEOUT_S}s",
        )
    return CheckResult("workshop_calls", PASS, "no call over its timeout")


def _guarded(name, row):
    try:
        return row()
    except Exception as exc:
        return CheckResult(name, FAIL, f"check crashed: {type(exc).__name__}")


def check_workshop():
    return [
        _guarded(CHECK_NAME, _pack_row),
        _guarded("workshop_beat", _beat_row),
        _guarded("workshop_validator", _validator_row),
        _guarded("workshop_geometry", _geometry_row),
        _guarded("workshop_calls", _calls_row),
        _guarded("workshop_sanitizer", _sanitizer_row),
        _guarded("workshop_vision_usage", _vision_usage_row),
    ]


def register():
    extensions.register_preflight(CHECK_NAME, check_workshop)

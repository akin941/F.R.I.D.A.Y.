"""The `workshop_pack` preflight rows (Phase 7 brief D13), registered with
the kernel's `ops.extensions` from `WorkshopConfig.ready()`. State only: no
network, no model call, nothing written.

Branch 1 rows: `workshop_pack` (installed, the three purposes tiered, the
caps within their hard ceilings), `workshop_beat` (the retention task on
the worker beat), `workshop_validator` (the self-test: the golden spec
passes, a `NaN` fixture and a cycle fixture fail) and `workshop_calls` (no
call `running` longer than WORKSHOP_CALL_TIMEOUT_S, else WARN). Branch 2a
adds the prompt, budget, sweep and candidate rows; branch 2b the
tessellator self-test `workshop_geometry` (the golden spec's triangle count
and STL byte length).
"""

import math
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.modules.workshop import spec as spec_module
from ops import extensions
from ops import preflight as ops_preflight
from ops.preflight import FAIL, PASS, WARN, CheckResult

CHECK_NAME = "workshop_pack"
PURPOSES = ("workshop.classify", "workshop.change", "workshop.build")
BEAT_TASKS = ("workshop.tasks.retention",)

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
    return CheckResult(
        CHECK_NAME,
        PASS,
        f"installed; caps: build {settings.WORKSHOP_BUILD_CAP_USD} USD, "
        f"day {settings.WORKSHOP_DAILY_CAP_USD} USD, {settings.WORKSHOP_CALLS_PER_DAY} calls/day",
    )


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
    ]


def register():
    extensions.register_preflight(CHECK_NAME, check_workshop)

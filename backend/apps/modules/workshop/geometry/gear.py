"""The gear outline (Phase 7 brief D11): an involute spur-gear profile as
`N = 16 * teeth` points in strictly increasing polar angle.

`r_pitch = module * teeth / 2`, `r_tip = r_pitch + module`, `r_root =
r_pitch - 1.25 * module`, `r_base = r_pitch * cos(pressure_angle)` (all from
`spec.gear_radii`); the tooth is half the circular pitch thick at the pitch
circle. Per tooth, in increasing angle: `GEAR_ROOT_SAMPLES` interior points
on the root arc of the gap before it, the leading flank's
`GEAR_FLANK_SAMPLES` involute points from `r_start = max(r_base, r_root)`
to `r_tip` (equal radius steps, both ends included), `GEAR_TIP_SAMPLES`
interior points on the tip arc, the trailing flank's points back from
`r_tip` to `r_start`. When `r_root < r_base` there is no radial segment
below the base circle: the last root point joins the flank's base-circle
point by a straight chord, so no two points share a polar angle.
"""

import math

from apps.modules.workshop.spec import (
    GEAR_FLANK_SAMPLES,
    GEAR_ROOT_SAMPLES,
    GEAR_TIP_SAMPLES,
    gear_radii,
    with_defaults,
)


def _involute(angle):
    return math.tan(angle) - angle


def outline_polar(params):
    """The outline as `[(angle, radius), ...]`, angles strictly increasing
    within `(0, 2*pi]`."""
    p = with_defaults("gear", params)
    teeth = p["teeth"]
    _, r_tip, r_root, r_base = gear_radii(p)
    r_start = max(r_base, r_root)
    pitch_angle = 2 * math.pi / teeth
    inv_alpha = _involute(math.radians(p["pressure_angle"]))

    def half_angle(radius):
        # The tooth's half thickness as an angle at `radius` (>= r_base).
        alpha = math.acos(min(1.0, r_base / radius))
        return math.pi / (2 * teeth) + inv_alpha - _involute(alpha)

    step = (r_tip - r_start) / (GEAR_FLANK_SAMPLES - 1)
    flank = [r_start + step * k for k in range(GEAR_FLANK_SAMPLES - 1)] + [r_tip]
    flank_half = [half_angle(radius) for radius in flank]
    start_half = flank_half[0]
    tip_half = flank_half[-1]

    points = []
    for tooth in range(teeth):
        # Tooth k's trailing flank ends at exactly (k + 1) * pitch, so the
        # gap before tooth 0 starts at angle 0 and the last point is 2*pi.
        centre = pitch_angle * (tooth + 1) - start_half
        gap_start = centre - pitch_angle + start_half
        gap_end = centre - start_half
        for k in range(1, GEAR_ROOT_SAMPLES + 1):
            t = k / (GEAR_ROOT_SAMPLES + 1)
            points.append((gap_start + (gap_end - gap_start) * t, r_root))
        for radius, half in zip(flank, flank_half, strict=True):
            points.append((centre - half, radius))
        for k in range(1, GEAR_TIP_SAMPLES + 1):
            t = k / (GEAR_TIP_SAMPLES + 1)
            points.append((centre - tip_half + 2 * tip_half * t, r_tip))
        for radius, half in zip(reversed(flank), reversed(flank_half), strict=True):
            points.append((centre + half, radius))
    return points


def outline_xy(params):
    """The outline as `[(x, y), ...]` plus the polar angles."""
    polar = outline_polar(params)
    return [(r * math.cos(a), r * math.sin(a)) for a, r in polar], [a for a, _ in polar]

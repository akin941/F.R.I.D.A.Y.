"""One mesh function per part kind (Phase 7 brief D11): `params` (already
validated) -> `(positions, indices)` in the part's local space, millimetres.
`positions` is a flat `[x0, y0, z0, x1, ...]` list of floats, `indices` a
flat list of vertex indices, three per triangle, counter-clockwise seen
from outside (so the right-hand normal points out of the solid).

Placement in local space (mirrored by the stage):
- `box`, `sphere`, `torus`: centred on the origin (the torus lies in the XY
  plane around the Z axis, as three's `TorusGeometry`);
- `cylinder`, `cone`, `gear`, `extrusion`: the base in the XY plane at
  `z = 0`, along `+Z` up to the height / thickness / depth; round kinds
  are centred on the Z axis, an extrusion's profile is in its own XY.

Vertices are shared only within one smooth surface (a sphere, a torus, the
side wall of a cylinder or cone, a bore wall); every flat face and every
hard edge gets its own copy (box faces, caps, annulus faces, each gear and
extrusion side quad, the cone's apex per segment), so the client's
`computeVertexNormals` gives smooth curved walls and sharp edges.

Triangle counts are not defined here: each function produces exactly
`spec.triangle_count(kind, params)` triangles (the constants and formulas
belong to `spec.py`; the tests assert the equality).
"""

import math

from apps.modules.workshop.geometry import gear as gear_outline
from apps.modules.workshop.spec import SPHERE_RINGS, polygon_area, with_defaults


class _Builder:
    __slots__ = ("indices", "positions")

    def __init__(self):
        self.positions = []
        self.indices = []

    def vertex(self, x, y, z):
        index = len(self.positions) // 3
        self.positions.extend((float(x), float(y), float(z)))
        return index

    def ring(self, points, z):
        """A new vertex per `(x, y)` at height `z`; their indices."""
        return [self.vertex(x, y, z) for x, y in points]

    def tri(self, a, b, c):
        self.indices.extend((a, b, c))

    def quad(self, a, b, c, d):
        """Two triangles for the counter-clockwise quad a-b-c-d."""
        self.indices.extend((a, b, c, a, c, d))

    def wall(self, bottom, top, *, inward=False):
        """A closed band between two rings of equal length (shared
        vertices): outward for a counter-clockwise ring, else inward."""
        count = len(bottom)
        for i in range(count):
            j = (i + 1) % count
            if inward:
                self.quad(bottom[i], top[i], top[j], bottom[j])
            else:
                self.quad(bottom[i], bottom[j], top[j], top[i])

    def faceted_wall(self, points, height):
        """One quad per edge of a counter-clockwise outline, each with its
        own four vertices (every edge of the wall is hard)."""
        count = len(points)
        for i in range(count):
            (x0, y0), (x1, y1) = points[i], points[(i + 1) % count]
            self.quad(
                self.vertex(x0, y0, 0),
                self.vertex(x1, y1, 0),
                self.vertex(x1, y1, height),
                self.vertex(x0, y0, height),
            )

    def fan(self, points, z, *, up):
        """A cap: a centre vertex and a fan over a star-shaped,
        counter-clockwise outline (own vertices), facing +Z or -Z."""
        centre = self.vertex(0, 0, z)
        rim = self.ring(points, z)
        count = len(rim)
        for i in range(count):
            j = (i + 1) % count
            if up:
                self.tri(centre, rim[i], rim[j])
            else:
                self.tri(centre, rim[j], rim[i])

    def annulus(self, outer, inner, z, *, up):
        """The strip between two rings at the same polar angles (own
        vertices), facing +Z or -Z."""
        o = self.ring(outer, z)
        n = self.ring(inner, z)
        count = len(o)
        for i in range(count):
            j = (i + 1) % count
            if up:
                self.quad(o[i], o[j], n[j], n[i])
            else:
                self.quad(o[i], n[i], n[j], o[j])

    def result(self):
        return self.positions, self.indices


def _circle(radius, segments):
    step = 2 * math.pi / segments
    return [(radius * math.cos(step * i), radius * math.sin(step * i)) for i in range(segments)]


def box(params):
    hx, hy, hz = params["x"] / 2, params["y"] / 2, params["z"] / 2
    b = _Builder()
    corners = {
        (sx, sy, sz): (sx * hx, sy * hy, sz * hz)
        for sx in (-1, 1)
        for sy in (-1, 1)
        for sz in (-1, 1)
    }
    # Each face's corners counter-clockwise seen from outside.
    faces = (
        ((1, -1, -1), (1, 1, -1), (1, 1, 1), (1, -1, 1)),  # +X
        ((-1, 1, -1), (-1, -1, -1), (-1, -1, 1), (-1, 1, 1)),  # -X
        ((1, 1, -1), (-1, 1, -1), (-1, 1, 1), (1, 1, 1)),  # +Y
        ((-1, -1, -1), (1, -1, -1), (1, -1, 1), (-1, -1, 1)),  # -Y
        ((-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)),  # +Z
        ((-1, 1, -1), (1, 1, -1), (1, -1, -1), (-1, -1, -1)),  # -Z
    )
    for face in faces:
        b.quad(*(b.vertex(*corners[corner]) for corner in face))
    return b.result()


def cylinder(params):
    p = with_defaults("cylinder", params)
    radius, height, segments, bore = p["radius"], p["height"], p["segments"], p["bore_radius"]
    outer = _circle(radius, segments)
    b = _Builder()
    b.wall(b.ring(outer, 0), b.ring(outer, height))
    if bore > 0:
        inner = _circle(bore, segments)
        b.wall(b.ring(inner, 0), b.ring(inner, height), inward=True)
        b.annulus(outer, inner, 0, up=False)
        b.annulus(outer, inner, height, up=True)
    else:
        b.fan(outer, 0, up=False)
        b.fan(outer, height, up=True)
    return b.result()


def cone(params):
    p = with_defaults("cone", params)
    radius, height, segments = p["radius"], p["height"], p["segments"]
    outer = _circle(radius, segments)
    b = _Builder()
    rim = b.ring(outer, 0)
    for i in range(segments):
        # One apex vertex per segment: the apex is a hard point.
        b.tri(rim[i], rim[(i + 1) % segments], b.vertex(0, 0, height))
    b.fan(outer, 0, up=False)
    return b.result()


def sphere(params):
    p = with_defaults("sphere", params)
    radius, segments = p["radius"], p["segments"]
    rings = SPHERE_RINGS(segments)
    b = _Builder()
    north = b.vertex(0, 0, radius)
    south = b.vertex(0, 0, -radius)
    latitude = []
    for k in range(1, rings):
        theta = math.pi * k / rings
        ring_radius = radius * math.sin(theta)
        latitude.append(b.ring(_circle(ring_radius, segments), radius * math.cos(theta)))
    for i in range(segments):
        j = (i + 1) % segments
        b.tri(north, latitude[0][i], latitude[0][j])
        b.tri(south, latitude[-1][j], latitude[-1][i])
    for upper, lower in zip(latitude, latitude[1:], strict=False):
        b.wall(lower, upper)
    return b.result()


def torus(params):
    radius, tube = params["radius"], params["tube"]
    radial, tubular = params["radial_segments"], params["tubular_segments"]
    b = _Builder()
    grid = []
    for j in range(tubular):
        u = 2 * math.pi * j / tubular
        row = []
        for i in range(radial):
            v = 2 * math.pi * i / radial
            distance = radius + tube * math.cos(v)
            row.append(b.vertex(distance * math.cos(u), distance * math.sin(u), tube * math.sin(v)))
        grid.append(row)
    for j in range(tubular):
        jn = (j + 1) % tubular
        for i in range(radial):
            iN = (i + 1) % radial  # noqa: N806
            b.quad(grid[j][i], grid[jn][i], grid[jn][iN], grid[j][iN])
    return b.result()


def gear(params):
    p = with_defaults("gear", params)
    thickness, bore = p["thickness"], p["bore_radius"]
    outline, angles = gear_outline.outline_xy(p)
    b = _Builder()
    b.faceted_wall(outline, thickness)
    if bore > 0:
        # The annulus strip: a bore ring at exactly the outline's angles.
        inner = [(bore * math.cos(a), bore * math.sin(a)) for a in angles]
        b.wall(b.ring(inner, 0), b.ring(inner, thickness), inward=True)
        b.annulus(outline, inner, 0, up=False)
        b.annulus(outline, inner, thickness, up=True)
    else:
        b.fan(outline, 0, up=False)
        b.fan(outline, thickness, up=True)
    return b.result()


# --- extrusion: ear clipping (p <= 128) ---------------------------------------


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _in_triangle(point, a, b, c):
    """`point` inside or on the counter-clockwise triangle a-b-c."""
    return _cross(a, b, point) >= 0 and _cross(b, c, point) >= 0 and _cross(c, a, point) >= 0


def ear_clip(points):
    """Triangles `(i, j, k)` (indices into `points`, counter-clockwise) of a
    simple counter-clockwise polygon: `len(points) - 2` of them."""
    remaining = list(range(len(points)))
    triangles = []
    # A relative epsilon: `_cross` is an area (length squared), so a vertex
    # counts as convex only when its turn is clearly above float noise for
    # this profile's size; a near-straight vertex is skipped like a straight
    # one rather than clipped as a sliver ear.
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) if points else 0.0
    epsilon = 1e-12 * (span * span or 1.0)
    while len(remaining) > 3:
        count = len(remaining)
        chosen = None
        for position in range(count):
            i, j, k = (
                remaining[position - 1],
                remaining[position],
                remaining[(position + 1) % count],
            )
            a, b, c = points[i], points[j], points[k]
            if _cross(a, b, c) <= epsilon:
                continue  # reflex or (near-)straight: not an ear
            if any(
                _in_triangle(points[other], a, b, c)
                for other in remaining
                if other not in (i, j, k)
            ):
                continue
            chosen = position
            break
        if chosen is None:
            # Unreachable for a validated profile (simple, no three
            # collinear consecutive vertices) in exact arithmetic; with
            # float noise -- or a degenerate input the validator would have
            # refused -- clip the most convex vertex so the count holds
            # (`test_ear_clip_fallback_keeps_the_count` drives it directly).
            chosen = max(
                range(count),
                key=lambda pos: _cross(
                    points[remaining[pos - 1]],
                    points[remaining[pos]],
                    points[remaining[(pos + 1) % count]],
                ),
            )
        triangles.append(
            (remaining[chosen - 1], remaining[chosen], remaining[(chosen + 1) % count])
        )
        del remaining[chosen]
    triangles.append(tuple(remaining))
    return triangles


def extrusion(params):
    profile = [(float(x), float(y)) for x, y in params["profile"]]
    if polygon_area(profile) < 0:
        profile.reverse()  # normalised to counter-clockwise
    depth = params["depth"]
    caps = ear_clip(profile)
    b = _Builder()
    bottom = b.ring(profile, 0)
    for i, j, k in caps:
        b.tri(bottom[i], bottom[k], bottom[j])
    top = b.ring(profile, depth)
    for i, j, k in caps:
        b.tri(top[i], top[j], top[k])
    b.faceted_wall(profile, depth)
    return b.result()


KIND_MESHES = {
    "box": box,
    "cylinder": cylinder,
    "sphere": sphere,
    "cone": cone,
    "torus": torus,
    "gear": gear,
    "extrusion": extrusion,
}

"""Phase 7 D11 (branch 2b): the tessellator. For every kind and parameter
edge: exactly `spec.triangle_count(kind, params)` triangles (the counts are
owned by `spec.py`; nothing here defines one), a closed mesh (vertices
welded by position at 1e-6 mm, every edge used by exactly two triangles in
opposite directions), positive volume (outward winding), no degenerate
triangle; the gear outline's strictly increasing angles for every allowed
`(teeth, pressure_angle)`; hard edges and label anchors; the golden
transform fixtures; the STL format; the 150 000-triangle timing."""

import copy
import json
import math
import struct
import time
from collections import Counter
from pathlib import Path

import pytest

from apps.modules.workshop import geometry
from apps.modules.workshop import spec as spec_module
from apps.modules.workshop.geometry import gear as gear_outline
from apps.modules.workshop.geometry.meshes import KIND_MESHES, ear_clip
from apps.modules.workshop.geometry.stl import HEADER, stl_size, write_stl
from apps.modules.workshop.geometry.transforms import apply, world_matrices
from apps.modules.workshop.tests.conftest import make_spec, part

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _star(points, outer, inner):
    out = []
    for k in range(points):
        angle = math.pi * k / (points / 2)
        radius = outer if k % 2 == 0 else inner
        out.append([round(radius * math.cos(angle), 6), round(radius * math.sin(angle), 6)])
    return out


def _gear_cases():
    cases = []
    for teeth in (8, 9, 41, 42, 79, 200):
        for module in (0.2, 1.0, 20):
            for pressure in (14.5, 20):
                base = {"teeth": teeth, "module": module, "thickness": 0.1}
                params = {**base, "pressure_angle": pressure}
                if spec_module.gear_tip_land(params) < 0.05 * module:
                    continue
                bore_max = spec_module.gear_bore_max(params)
                cases.append(params)
                cases.append({**params, "thickness": 500, "bore_radius": 0.1})
                cases.append({**params, "bore_radius": bore_max})
    return cases


# Every kind at its range edges (D3), defaults included.
CASES = [
    ("box", {"x": 0.1, "y": 0.1, "z": 0.1}),
    ("box", {"x": 2000, "y": 0.1, "z": 2000}),
    ("cylinder", {"radius": 0.05, "height": 0.1}),
    ("cylinder", {"radius": 0.05, "height": 2000, "segments": 96, "bore_radius": 0.045}),
    ("cylinder", {"radius": 1000, "height": 0.1, "segments": 8, "bore_radius": 990}),
    ("cylinder", {"radius": 1000, "height": 2000, "segments": 96, "bore_radius": 0.01}),
    ("cone", {"radius": 0.05, "height": 0.1, "segments": 8}),
    ("cone", {"radius": 1000, "height": 2000, "segments": 96}),
    ("cone", {"radius": 3, "height": 5}),
    ("sphere", {"radius": 0.05, "segments": 64}),
    ("sphere", {"radius": 1000, "segments": 8}),
    ("sphere", {"radius": 2, "segments": 9}),
    ("sphere", {"radius": 2}),
    ("torus", {"radius": 0.1, "tube": 0.05, "radial_segments": 48, "tubular_segments": 128}),
    ("torus", {"radius": 1000, "tube": 900, "radial_segments": 6, "tubular_segments": 8}),
    ("torus", {"radius": 10, "tube": 0.05, "radial_segments": 6, "tubular_segments": 128}),
    *(("gear", params) for params in _gear_cases()),
    ("extrusion", {"profile": [[0, 0], [1, 0], [0, 1]], "depth": 0.1}),
    ("extrusion", {"profile": [[0, 0], [0, 1], [1, 0]], "depth": 2000}),  # clockwise
    (
        "extrusion",
        {"profile": [[-2000, -2000], [2000, -2000], [2000, 2000], [-2000, 2000]], "depth": 5},
    ),
    ("extrusion", {"profile": [[0, 0], [6, 0], [6, 6], [3, 3], [0, 6]], "depth": 1}),  # concave
    ("extrusion", {"profile": _star(128, 50, 20), "depth": 3}),
    ("extrusion", {"profile": list(reversed(_star(128, 50, 49))), "depth": 3}),
    (
        "extrusion",
        {
            "profile": [
                [0, 0],
                [10, 0],
                [10, 10],
                [9, 1],
                [8, 10],
                [7, 1],
                [6, 10],
                [5, 1],
                [4, 10],
                [3, 1],
                [2, 10],
                [1, 1],
                [0, 10],
            ],
            "depth": 2,
        },
    ),
]


def _ids(case):
    kind, params = case
    return kind + ":" + ",".join(f"{k}={v}" for k, v in params.items() if k != "profile")


def _valid_part(kind, params):
    spec = spec_module.validate_spec(make_spec(part("p", kind=kind, params=params)))
    return spec["parts"][0]


@pytest.fixture(params=CASES, ids=[_ids(case) for case in CASES])
def case(request):
    kind, params = request.param
    return _valid_part(kind, copy.deepcopy(params))


def test_every_case_is_a_valid_part_and_every_kind_is_covered():
    kinds = {kind for kind, _ in CASES}
    assert kinds == set(spec_module.KINDS) == set(KIND_MESHES)
    for kind, params in CASES:
        _valid_part(kind, params)  # raises SpecError otherwise
    gears = [params for kind, params in CASES if kind == "gear"]
    assert {params["pressure_angle"] for params in gears} == {14.5, 20}
    assert {8, 200} <= {params["teeth"] for params in gears}


def _welded(mesh):
    p = mesh.positions

    def key(index):
        return tuple(round(p[3 * index + axis] * 1e6) for axis in range(3))

    triangles = []
    for t in range(0, len(mesh.indices), 3):
        triangles.append(tuple(key(i) for i in mesh.indices[t : t + 3]))
    return triangles


def test_triangle_count_is_the_validators(case):
    mesh = geometry.part_mesh(case)
    assert mesh.triangle_count == spec_module.triangle_count(case["kind"], case["params"])
    assert len(mesh.indices) % 3 == 0 and len(mesh.positions) % 3 == 0
    assert all(0 <= i < mesh.vertex_count for i in mesh.indices)
    assert all(math.isfinite(v) for v in mesh.positions)


def test_mesh_is_closed_and_outward(case):
    mesh = geometry.part_mesh(case)
    directed = Counter()
    volume = 0.0
    for a, b, c in _welded(mesh):
        assert len({a, b, c}) == 3
        for u, v in ((a, b), (b, c), (c, a)):
            directed[(u, v)] += 1
    for (u, v), count in directed.items():
        # Every edge is used by exactly two triangles, once each way.
        assert count == 1 and directed[(v, u)] == 1
    p = mesh.positions
    for t in range(0, len(mesh.indices), 3):
        a, b, c = (p[3 * i : 3 * i + 3] for i in mesh.indices[t : t + 3])
        volume += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        ) / 6
    assert volume > 0


def _area(a, b, c):
    ux, uy, uz = (b[i] - a[i] for i in range(3))
    vx, vy, vz = (c[i] - a[i] for i in range(3))
    return (
        math.sqrt((uy * vz - uz * vy) ** 2 + (uz * vx - ux * vz) ** 2 + (ux * vy - uy * vx) ** 2)
        / 2
    )


def test_no_degenerate_triangle(case):
    mesh = geometry.part_mesh(case)
    p = mesh.positions
    smallest = min(
        _area(*(p[3 * i : 3 * i + 3] for i in mesh.indices[t : t + 3]))
        for t in range(0, len(mesh.indices), 3)
    )
    assert smallest > 1e-9


def test_volumes_match_the_solids():
    box = geometry.part_mesh(_valid_part("box", {"x": 2, "y": 3, "z": 4}))
    assert _volume(box) == pytest.approx(24)
    cylinder = geometry.part_mesh(
        _valid_part("cylinder", {"radius": 5, "height": 2, "segments": 96})
    )
    assert _volume(cylinder) == pytest.approx(math.pi * 25 * 2, rel=2e-3)
    bored = geometry.part_mesh(
        _valid_part("cylinder", {"radius": 5, "height": 2, "segments": 96, "bore_radius": 2})
    )
    assert _volume(bored) == pytest.approx(math.pi * 21 * 2, rel=2e-3)
    extrusion = geometry.part_mesh(
        _valid_part("extrusion", {"profile": [[0, 0], [0, 4], [4, 4], [4, 0]], "depth": 3})
    )
    assert _volume(extrusion) == pytest.approx(48)


def _volume(mesh):
    p = mesh.positions
    total = 0.0
    for t in range(0, len(mesh.indices), 3):
        a, b, c = (p[3 * i : 3 * i + 3] for i in mesh.indices[t : t + 3])
        total += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        ) / 6
    return total


# --- placement, hard edges, anchors --------------------------------------------


def test_local_placement_per_kind():
    def bbox(kind, params):
        return geometry.part_mesh(_valid_part(kind, params)).bbox

    assert bbox("box", {"x": 2, "y": 4, "z": 6}) == ((-1, -2, -3), (1, 2, 3))
    low, high = bbox("sphere", {"radius": 3})
    assert low == pytest.approx((-3, -3, -3)) and high == pytest.approx((3, 3, 3))
    low, high = bbox("torus", {"radius": 5, "tube": 1, "radial_segments": 8, "tubular_segments": 8})
    assert low[2] == pytest.approx(-1) and high[2] == pytest.approx(1)
    for kind, params, top in (
        ("cylinder", {"radius": 2, "height": 7}, 7),
        ("cone", {"radius": 2, "height": 5}, 5),
        ("gear", {"teeth": 12, "module": 1, "thickness": 3}, 3),
        ("extrusion", {"profile": [[0, 0], [2, 0], [0, 2]], "depth": 4}, 4),
    ):
        low, high = bbox(kind, params)
        assert (low[2], high[2]) == (0, top), kind


def test_hard_edges_get_their_own_vertices():
    box = geometry.part_mesh(_valid_part("box", {"x": 1, "y": 1, "z": 1}))
    assert box.vertex_count == 24  # 6 faces x 4 corners
    n = 16
    solid = geometry.part_mesh(_valid_part("cylinder", {"radius": 1, "height": 1, "segments": n}))
    assert solid.vertex_count == 2 * n + 2 * (n + 1)  # shared wall, own caps
    cone = geometry.part_mesh(_valid_part("cone", {"radius": 1, "height": 1, "segments": n}))
    assert cone.vertex_count == n + n + (n + 1)  # rim, an apex per segment, base
    sphere = geometry.part_mesh(_valid_part("sphere", {"radius": 1, "segments": n}))
    assert sphere.vertex_count == 2 + n * (spec_module.SPHERE_RINGS(n) - 1)
    teeth = 10
    points = spec_module.gear_outline_points(teeth)
    gear = geometry.part_mesh(
        _valid_part("gear", {"teeth": teeth, "module": 2, "thickness": 1, "bore_radius": 1})
    )
    # 4 per side quad, two annulus faces (2N each), a shared bore wall (2N).
    assert gear.vertex_count == 4 * points + 4 * points + 2 * points


def test_label_anchor_is_a_real_vertex_at_the_named_side():
    def anchor(kind, params, name):
        built = _valid_part(kind, params)
        built["label"] = {"text": "Etiket", "anchor": name}
        mesh = geometry.part_mesh(built)
        vertices = {tuple(mesh.positions[i : i + 3]) for i in range(0, len(mesh.positions), 3)}
        assert mesh.label_anchor in vertices
        return mesh.label_anchor

    box = {"x": 4, "y": 6, "z": 2}
    assert anchor("box", box, "top")[2] == 1
    assert anchor("box", box, "bottom")[2] == -1
    assert anchor("box", box, "left")[0] == -2
    assert anchor("box", box, "right")[0] == 2
    assert anchor("box", box, "front")[1] == -3
    assert anchor("box", box, "back")[1] == 3
    # The centre of a bored gear is empty: the anchor is still on the mesh.
    gear = {"teeth": 20, "module": 1, "thickness": 2, "bore_radius": 3}
    x, y, _ = anchor("gear", gear, "center")
    assert math.hypot(x, y) == pytest.approx(3)
    assert geometry.part_mesh(_valid_part("box", box)).label_anchor is None


# --- the gear outline ----------------------------------------------------------


@pytest.mark.parametrize("pressure", [14.5, 20])
def test_gear_outline_angles_strictly_increase_for_every_allowed_gear(pressure):
    allowed = 0
    for teeth in range(8, 201):
        params = {"teeth": teeth, "module": 1.0, "thickness": 1, "pressure_angle": pressure}
        if spec_module.gear_tip_land(params) < 0.05:
            continue  # the validator refuses it
        allowed += 1
        polar = gear_outline.outline_polar(params)
        assert len(polar) == spec_module.gear_outline_points(teeth)
        angles = [angle for angle, _ in polar]
        assert all(b > a for a, b in zip(angles, angles[1:], strict=False)), teeth
        assert angles[0] > 0 and angles[-1] == pytest.approx(2 * math.pi)
        # Root interior points sit on the root circle, flanks within the tip.
        _, r_tip, r_root, _ = spec_module.gear_radii(params)
        radii = [radius for _, radius in polar]
        assert min(radii) == pytest.approx(r_root) and max(radii) == pytest.approx(r_tip)
    assert allowed > 150


def test_gear_outline_follows_the_d11_sequence():
    params = {"teeth": 20, "module": 2.0, "thickness": 1, "pressure_angle": 20}
    _, r_tip, r_root, r_base = spec_module.gear_radii(params)
    r_start = max(r_base, r_root)
    tooth = [radius for _, radius in gear_outline.outline_polar(params)[:16]]
    flank = tooth[2:8]
    assert tooth[:2] == [r_root, r_root]
    assert flank[0] == pytest.approx(r_start) and flank[-1] == pytest.approx(r_tip)
    steps = [b - a for a, b in zip(flank, flank[1:], strict=False)]
    assert steps == pytest.approx([steps[0]] * 5)
    assert tooth[8:10] == [r_tip, r_tip]
    assert tooth[10:16] == pytest.approx(list(reversed(flank)))


def test_ear_clip_counts_and_orientation():
    star = [tuple(point) for point in _star(128, 50, 20)]
    triangles = ear_clip(star)
    assert len(triangles) == len(star) - 2
    for i, j, k in triangles:
        a, b, c = star[i], star[j], star[k]
        assert (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) > 0
    total = sum(
        abs(
            (star[j][0] - star[i][0]) * (star[k][1] - star[i][1])
            - (star[j][1] - star[i][1]) * (star[k][0] - star[i][0])
        )
        / 2
        for i, j, k in triangles
    )
    assert total == pytest.approx(spec_module.polygon_area(star))


def test_ear_clip_fallback_keeps_the_count():
    """No vertex is an ear (every turn is straight -- input the validator
    refuses as `profile`): the most-convex-vertex fallback still clips
    `n - 2` triangles and terminates."""
    line = [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0), (3.0, 0.0), (4.0, 0.0)]
    triangles = ear_clip(line)
    assert len(triangles) == len(line) - 2
    assert sorted({index for tri in triangles for index in tri}) == list(range(len(line)))


def test_ear_clip_skips_a_near_straight_vertex_at_any_scale():
    """The relative epsilon: a vertex whose turn is float noise for the
    profile's size is never clipped as a sliver ear, at 1 mm or 1 km."""
    for size in (1.0, 1_000.0, 1_000_000.0):
        # A vertex just below the bottom edge: in exact arithmetic a (tiny)
        # convex turn, so `<= 0` would clip it first as a sliver.
        square = [
            (size / 2, -size * 1e-15),
            (size, 0.0),
            (size, size),
            (0.0, size),
            (0.0, 0.0),
        ]
        triangles = ear_clip(square)
        assert len(triangles) == len(square) - 2
        assert triangles[0][1] != 0, f"clipped the near-straight vertex first at {size}"


# --- transforms and the golden fixtures ----------------------------------------


def _step(transform, point):
    """An independent path: scale, rotate about Z, Y, then X, translate."""
    x, y, z = (point[i] * transform["scale"][i] for i in range(3))
    ax, ay, az = (math.radians(v) for v in transform["rotation"])
    x, y = x * math.cos(az) - y * math.sin(az), x * math.sin(az) + y * math.cos(az)
    x, z = x * math.cos(ay) + z * math.sin(ay), -x * math.sin(ay) + z * math.cos(ay)
    y, z = y * math.cos(ax) - z * math.sin(ax), y * math.sin(ax) + z * math.cos(ax)
    p = transform["position"]
    return [x + p[0], y + p[1], z + p[2]]


def _independent_world(spec, part_id, point):
    parts = {row["id"]: row for row in spec["parts"]}
    node = part_id
    while node is not None:
        point = _step(parts[node]["transform"], point)
        node = parts[node]["parent"]
    return point


GOLDEN = sorted(FIXTURES.glob("golden_*.json"))


def test_there_are_golden_fixtures():
    assert {path.name for path in GOLDEN} >= {"golden_clock.json", "golden_chain.json"}


@pytest.mark.parametrize("path", GOLDEN, ids=[path.stem for path in GOLDEN])
def test_golden_fixture_world_samples(path):
    fixture = json.loads(path.read_text())
    assert fixture["geometry_version"] == geometry.GEOMETRY_VERSION
    assert fixture["euler_order"] == "XYZ"
    spec = spec_module.validate_spec(fixture["spec"])
    assert spec == fixture["spec"]  # stored canonical (validated) already
    meshes = {mesh.id: mesh for mesh in geometry.tessellate(spec)}
    assert sum(mesh.triangle_count for mesh in meshes.values()) == fixture["triangles"]
    assert fixture["triangles"] == spec_module.spec_triangles(spec)
    assert len(write_stl(spec)) == fixture["stl_bytes"]
    worlds = world_matrices(spec)
    tolerance = fixture["tolerance_mm"]
    assert tolerance == 1e-4 and fixture["samples"]
    for sample in fixture["samples"]:
        mesh = meshes[sample["part"]]
        local = mesh.positions[3 * sample["vertex"] : 3 * sample["vertex"] + 3]
        assert local == pytest.approx(sample["local"], abs=1e-9)
        world = apply(worlds[sample["part"]], *sample["local"])
        assert world == pytest.approx(sample["world"], abs=tolerance)
        independent = _independent_world(spec, sample["part"], sample["local"])
        assert independent == pytest.approx(sample["world"], abs=tolerance)


def test_a_hand_checked_transform():
    fixture = json.loads((FIXTURES / "golden_clock.json").read_text())
    worlds = world_matrices(fixture["spec"])
    # hand: rotated 90 deg about Z, at (1, 2, 3) under hour_gear at (0, 0, 6).
    assert apply(worlds["hand"], 1, 0, 0) == pytest.approx((1, 3, 9))
    assert apply(worlds["hand"], 0, 1, 0) == pytest.approx((0, 2, 9))
    rotation = {"position": [0, 0, 0], "rotation": [90, 90, 0], "scale": [1, 1, 1]}
    spec = make_spec(part("a", transform=rotation))
    # Rx(90) * Ry(90) applied to +X: Ry takes +X to -Z, Rx takes -Z to +Y.
    assert apply(world_matrices(spec)["a"], 1, 0, 0) == pytest.approx((0, 1, 0), abs=1e-12)


# --- STL -------------------------------------------------------------------------


def read_stl(data):
    """A small test reader of binary STL: (header, [(normal, a, b, c)])."""
    header = data[:80]
    (count,) = struct.unpack_from("<I", data, 80)
    assert len(data) == 84 + 50 * count
    facets = []
    for t in range(count):
        values = struct.unpack_from("<12fH", data, 84 + 50 * t)
        assert values[12] == 0
        facets.append((values[0:3], values[3:6], values[6:9], values[9:12]))
    return header, facets


def test_stl_header_length_and_round_trip():
    fixture = json.loads((FIXTURES / "golden_chain.json").read_text())
    spec = fixture["spec"]
    data = write_stl(spec)
    header, facets = read_stl(data)
    assert header == HEADER and header.startswith(b"Friday Workshop STL v1\0")
    assert header[22:] == b"\0" * 58
    assert len(facets) == spec_module.spec_triangles(spec)
    assert len(data) == stl_size(len(facets)) == 84 + 50 * len(facets)
    worlds = world_matrices(spec)
    expected = []
    for mesh in geometry.tessellate(spec):
        p = mesh.positions
        for t in range(0, len(mesh.indices), 3):
            expected.append(
                [apply(worlds[mesh.id], *p[3 * i : 3 * i + 3]) for i in mesh.indices[t : t + 3]]
            )
    for (normal, a, b, c), want in zip(facets, expected, strict=True):
        for got, corner in zip((a, b, c), want, strict=True):
            assert got == pytest.approx(corner, rel=1e-6, abs=1e-4)
        length = math.sqrt(sum(v * v for v in normal))
        assert length == pytest.approx(1, abs=1e-5)
        # The facet normal agrees with the winding (outward).
        u = [b[i] - a[i] for i in range(3)]
        v = [c[i] - a[i] for i in range(3)]
        cross = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        assert sum(n * w for n, w in zip(normal, cross, strict=True)) > 0


def test_stl_ignores_animation_and_text():
    spec = spec_module.validate_spec(
        make_spec(
            part(
                "spinner",
                label={"text": "Gizli etiket", "anchor": "top"},
                animation={"kind": "rotate", "axis": "z", "rpm": 30},
            ),
            title="Başlık metni",
        )
    )
    still = copy.deepcopy(spec)
    still["parts"][0]["animation"] = None
    still["parts"][0]["label"] = None
    still["title"] = "Başka"
    assert write_stl(spec) == write_stl(still)


# --- the triangle budget, measured -------------------------------------------------


def max_triangle_spec():
    """Exactly WORKSHOP_MAX_TRIANGLES (150 000): five bored 200-tooth gears
    (5 x 25 600), two 40 x 125 tori and one 10 x 100 torus."""
    gear = {"teeth": 200, "module": 1.0, "thickness": 5, "bore_radius": 10}
    parts = [
        part(
            f"gear_{k}",
            kind="gear",
            params=gear,
            transform={"position": [0, 0, 6 * k], "rotation": [0, 0, k], "scale": [1, 1, 1]},
        )
        for k in range(5)
    ]
    parts.append(
        part(
            "torus_a",
            kind="torus",
            params={"radius": 50, "tube": 5, "radial_segments": 40, "tubular_segments": 125},
        )
    )
    parts.append(
        part(
            "torus_b",
            kind="torus",
            params={"radius": 60, "tube": 5, "radial_segments": 40, "tubular_segments": 125},
            parent="torus_a",
        )
    )
    parts.append(
        part(
            "torus_c",
            kind="torus",
            params={"radius": 70, "tube": 5, "radial_segments": 10, "tubular_segments": 100},
            parent="torus_b",
        )
    )
    return spec_module.validate_spec(make_spec(*parts))


def test_a_150k_triangle_spec_tessellates_and_writes_stl_in_time():
    spec = max_triangle_spec()
    assert spec_module.spec_triangles(spec) == spec_module.DEFAULT_LIMITS.max_triangles == 150_000
    started = time.perf_counter()
    meshes = geometry.tessellate(spec)
    tessellated = time.perf_counter()
    data = write_stl(spec, meshes)
    finished = time.perf_counter()
    assert len(data) == 84 + 50 * 150_000
    print(  # recorded in ADR-026 "As landed" (decision 4); -s shows it
        f"\n150k triangles: tessellate {tessellated - started:.2f}s, "
        f"STL {finished - tessellated:.2f}s, total {finished - started:.2f}s"
    )
    assert finished - started < 20

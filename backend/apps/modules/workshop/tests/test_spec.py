"""Phase 7 D3: the part-stream validator corpus -- every key, every range
edge (and one ulp beyond), `NaN`/`Infinity` at every number position,
booleans for numbers, duplicate and unknown keys, cycles, depth, profile
self-intersection, the triangle budget, oversize JSON and the text rules.
Every refusal names a closed reason and a JSON path, never the value."""

import copy
import json
import math

import pytest

from apps.modules.workshop import spec as S
from apps.modules.workshop.tests.conftest import clock_spec, make_spec, part

LIMITS = S.DEFAULT_LIMITS


def refused(spec, reason, path=None):
    with pytest.raises(S.SpecError) as exc:
        S.validate_spec(spec)
    assert exc.value.reason == reason, (exc.value.reason, exc.value.path)
    if path is not None:
        assert exc.value.path == path
    return exc.value


def one(kind, params, **extra):
    return make_spec(part("p", kind=kind, params=params, **extra))


def up(x):
    return math.nextafter(x, math.inf)


def down(x):
    return math.nextafter(x, -math.inf)


VALID_PARAMS = {
    "box": {"x": 1, "y": 2, "z": 3},
    "cylinder": {"radius": 5, "height": 10, "segments": 32, "bore_radius": 2},
    "sphere": {"radius": 5, "segments": 24},
    "cone": {"radius": 5, "height": 10, "segments": 16},
    "torus": {"radius": 10, "tube": 2, "radial_segments": 12, "tubular_segments": 24},
    "gear": {"teeth": 20, "module": 1, "thickness": 3, "bore_radius": 2, "pressure_angle": 14.5},
    "extrusion": {"profile": [[0, 0], [10, 0], [10, 10], [0, 10]], "depth": 5},
}


def test_the_brief_example_validates_and_is_returned_unchanged():
    spec = clock_spec()
    assert S.validate_spec(spec) == spec
    assert S.spec_triangles(spec) == 12 + 8 * 16 * 48


@pytest.mark.parametrize("kind", sorted(VALID_PARAMS))
def test_every_kind_validates(kind):
    S.validate_spec(one(kind, VALID_PARAMS[kind]))


# --- range edges: (kind, key, low, high, high_open) ---
EDGES = [
    ("box", "x", 0.1, 2000, False),
    ("box", "y", 0.1, 2000, False),
    ("box", "z", 0.1, 2000, False),
    ("cylinder", "radius", 0.05, 1000, False),
    ("cylinder", "height", 0.1, 2000, False),
    ("sphere", "radius", 0.05, 1000, False),
    ("cone", "radius", 0.05, 1000, False),
    ("cone", "height", 0.1, 2000, False),
    ("torus", "radius", 0.1, 1000, False),
    ("gear", "module", 0.2, 20, False),
    ("gear", "thickness", 0.1, 500, False),
    ("extrusion", "depth", 0.1, 2000, False),
]


def _with(kind, key, value):
    params = copy.deepcopy(VALID_PARAMS[kind])
    params[key] = value
    if kind == "cylinder" and key == "radius":
        params["bore_radius"] = 0
    if kind == "torus" and key == "radius":
        params["tube"] = 0.05
    if kind == "gear" and key == "module":
        params["bore_radius"] = 0
    return one(kind, params)


@pytest.mark.parametrize(("kind", "key", "low", "high", "open_"), EDGES)
def test_range_edges_are_inclusive(kind, key, low, high, open_):
    S.validate_spec(_with(kind, key, low))
    S.validate_spec(_with(kind, key, high))


@pytest.mark.parametrize(("kind", "key", "low", "high", "open_"), EDGES)
def test_one_ulp_outside_is_refused(kind, key, low, high, open_):
    path = f"$.parts[0].params.{key}"
    refused(_with(kind, key, down(low)), "range", path)
    refused(_with(kind, key, up(high)), "range", path)


INT_EDGES = [
    ("cylinder", "segments", 8, 96),
    ("sphere", "segments", 8, 64),
    ("cone", "segments", 8, 96),
    ("torus", "radial_segments", 6, 48),
    ("torus", "tubular_segments", 8, 128),
    ("gear", "teeth", 8, 200),
]


@pytest.mark.parametrize(("kind", "key", "low", "high"), INT_EDGES)
def test_integer_edges(kind, key, low, high):
    S.validate_spec(_with(kind, key, low))
    S.validate_spec(_with(kind, key, high))
    refused(_with(kind, key, low - 1), "range")
    refused(_with(kind, key, high + 1), "range")
    refused(_with(kind, key, float(low)), "schema")  # a float is not a JSON integer
    refused(_with(kind, key, True), "schema")


def test_open_upper_bounds():
    cyl = copy.deepcopy(VALID_PARAMS["cylinder"])
    cyl["bore_radius"] = cyl["radius"]
    refused(one("cylinder", cyl), "range", "$.parts[0].params.bore_radius")
    cyl["bore_radius"] = down(cyl["radius"])
    S.validate_spec(one("cylinder", cyl))
    torus = copy.deepcopy(VALID_PARAMS["torus"])
    torus["tube"] = torus["radius"]
    refused(one("torus", torus), "range", "$.parts[0].params.tube")
    torus["tube"] = 0.049
    refused(one("torus", torus), "range")


def test_gear_bore_pressure_angle_and_tip_land():
    gear = copy.deepcopy(VALID_PARAMS["gear"])
    gear["pressure_angle"] = 20
    S.validate_spec(one("gear", gear))
    gear["pressure_angle"] = 25
    refused(one("gear", gear), "range", "$.parts[0].params.pressure_angle")
    gear["pressure_angle"] = 20
    gear["bore_radius"] = 0.05  # neither 0 nor >= 0.1
    refused(one("gear", gear), "range", "$.parts[0].params.bore_radius")
    gear["bore_radius"] = S.gear_bore_max(gear)
    S.validate_spec(one("gear", gear))
    gear["bore_radius"] = up(S.gear_bore_max(gear))
    refused(one("gear", gear), "range")
    # Every allowed tooth count passes the tip-land rule at both angles.
    for teeth in (8, 9, 200):
        for angle in (14.5, 20):
            params = {"teeth": teeth, "module": 1, "thickness": 1, "pressure_angle": angle}
            assert S.gear_tip_land(params) >= 0.05
            S.validate_spec(one("gear", params))


def test_the_tip_land_rule_refuses_a_pointed_tooth(monkeypatch):
    monkeypatch.setattr(S, "gear_tip_land", lambda params: 0.01)
    refused(one("gear", VALID_PARAMS["gear"]), "range", "$.parts[0].params.teeth")


# --- NaN / Infinity / booleans at every number position ---


def _number_paths(spec):
    def walk(node, path):
        if isinstance(node, bool):
            return
        if isinstance(node, int | float):
            yield path
        elif isinstance(node, dict):
            for key, value in node.items():
                yield from walk(value, (*path, key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from walk(value, (*path, index))

    yield from walk(spec, ())


def _set(spec, path, value):
    node = spec
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value


FULL = make_spec(
    part(
        "a",
        kind="extrusion",
        params=VALID_PARAMS["extrusion"],
        animation={"kind": "oscillate", "axis": "x", "amplitude_deg": 10, "period_s": 2},
    ),
    part(
        "b",
        kind="gear",
        params=VALID_PARAMS["gear"],
        parent="a",
        animation={"kind": "rotate", "axis": "y", "rpm": 3},
    ),
    *[
        part(k[:2] + "_p", kind=k, params=VALID_PARAMS[k])
        for k in ("box", "cylinder", "sphere", "cone", "torus")
    ],
)
NUMBER_PATHS = list(_number_paths(FULL))


def test_full_fixture_is_valid_and_has_many_number_positions():
    S.validate_spec(FULL)
    assert len(NUMBER_PATHS) > 60


@pytest.mark.parametrize("path", NUMBER_PATHS, ids=lambda p: ".".join(map(str, p)))
@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_non_finite_numbers_never_parse(path, literal):
    spec = copy.deepcopy(FULL)
    _set(spec, path, "__X__")
    text = json.dumps(spec).replace('"__X__"', literal)
    with pytest.raises(S.SpecError) as exc:
        S.parse_spec(text)
    assert exc.value.reason == "parse"


@pytest.mark.parametrize("path", NUMBER_PATHS, ids=lambda p: ".".join(map(str, p)))
def test_booleans_and_nan_objects_are_refused_where_numbers_are_expected(path):
    spec = copy.deepcopy(FULL)
    _set(spec, path, True)
    with pytest.raises(S.SpecError) as exc:
        S.validate_spec(spec)
    assert exc.value.reason == "schema"
    spec = copy.deepcopy(FULL)
    _set(spec, path, float("nan"))
    with pytest.raises(S.SpecError):
        S.validate_spec(spec)


# --- keys ---

REQUIRED_TOP = ["schema", "title", "units", "parts"]
REQUIRED_PART = ["id", "kind", "params", "parent", "transform", "material", "label", "animation"]


@pytest.mark.parametrize("key", REQUIRED_TOP)
def test_every_top_key_is_required(key):
    spec = clock_spec()
    del spec[key]
    refused(spec, "schema", "$")


@pytest.mark.parametrize("key", REQUIRED_PART)
def test_every_part_key_is_required(key):
    spec = clock_spec()
    del spec["parts"][0][key]
    refused(spec, "schema", "$.parts[0]")


@pytest.mark.parametrize("key", ["position", "rotation", "scale"])
def test_every_transform_key_is_required_and_bounded(key):
    spec = clock_spec()
    del spec["parts"][0]["transform"][key]
    refused(spec, "schema", "$.parts[0].transform")
    bounds = {"position": (-5000, 5000), "rotation": (-360, 360), "scale": (0.01, 100)}[key]
    for axis in range(3):
        for value, ok in (
            (bounds[0], True),
            (bounds[1], True),
            (down(bounds[0]), False),
            (up(bounds[1]), False),
        ):
            spec = clock_spec()
            spec["parts"][0]["transform"][key][axis] = value
            if ok:
                S.validate_spec(spec)
            else:
                refused(spec, "range", f"$.parts[0].transform.{key}[{axis}]")
    spec = clock_spec()
    spec["parts"][0]["transform"][key] = [0, 0]
    refused(spec, "schema")


@pytest.mark.parametrize(
    "where",
    [
        (),
        ("parts", 0),
        ("parts", 0, "params"),
        ("parts", 0, "transform"),
        ("parts", 0, "label"),
        ("parts", 1, "animation"),
    ],
)
def test_unknown_keys_are_refused_everywhere(where):
    spec = clock_spec()
    node = spec
    for key in where:
        node = node[key]
    node["onerror"] = "alert(1)"
    error = refused(spec, "schema")
    assert "alert" not in str(error) and "onerror" not in str(error)


def test_duplicate_keys_never_parse():
    text = json.dumps(clock_spec())
    doubled = text.replace('"units": "mm"', '"units": "mm", "units": "mm"')
    with pytest.raises(S.SpecError) as exc:
        S.parse_spec(doubled)
    assert exc.value.reason == "parse"


@pytest.mark.parametrize(
    ("key", "value"),
    [("schema", "friday.workshop/v2"), ("units", "cm"), ("parts", []), ("title", 5)],
)
def test_top_level_values(key, value):
    spec = clock_spec()
    spec[key] = value
    refused(spec, "schema")


def test_part_count_cap():
    parts = [part(f"p{i}") for i in range(LIMITS.max_parts)]
    S.validate_spec(make_spec(*parts))
    refused(make_spec(*parts, part("extra")), "range", "$.parts")


@pytest.mark.parametrize(("kind", "material"), [("cube", "brass"), ("box", "unobtainium")])
def test_closed_kinds_and_materials(kind, material):
    refused(make_spec(part("p", kind=kind, material=material)), "schema")


# --- ids, parents, cycles, depth ---


@pytest.mark.parametrize("bad", ["", "Base", "1st", "a-b", "a" * 41, "ünlü", "a b"])
def test_part_ids(bad):
    refused(make_spec(part(bad)), "id", "$.parts[0].id")


def test_longest_id_and_duplicate_ids():
    S.validate_spec(make_spec(part("a" * 40)))
    refused(make_spec(part("a"), part("a")), "id", "$.parts[1].id")


def test_parents():
    refused(make_spec(part("a", parent="ghost")), "parent", "$.parts[0].parent")
    refused(make_spec(part("a", parent="a")), "cycle")
    refused(make_spec(part("a", parent="b"), part("b", parent="a")), "cycle")
    refused(
        make_spec(part("r"), part("a", parent="c"), part("b", parent="a"), part("c", parent="b")),
        "cycle",
    )


def _chain(length):
    return make_spec(*[part(f"p{i}", parent=f"p{i - 1}" if i else None) for i in range(length)])


def test_depth_eight_passes_and_nine_is_refused():
    S.validate_spec(_chain(9))  # p8 has 8 ancestors
    refused(_chain(10), "depth", "$.parts[9].parent")


# --- text rules ---


@pytest.mark.parametrize(
    "text",
    [
        "",
        " leading",
        "trailing ",
        "line\nbreak",
        "tab\there",
        "bell\x07",
        "bidi\u202eoverride",
        "zero\u200bwidth",
        "private\ue000use",
        "unassigned\U000e0080x",
        "\u0301starts with a mark",
        "zalgo x\u0301\u0302\u0303\u0304\u0305",
        "x" * 61,
        "para\u2029sep",
    ],
)
def test_label_text_rules(text):
    spec = clock_spec()
    spec["parts"][0]["label"]["text"] = text
    error = refused(spec, "label", "$.parts[0].label.text")
    assert text.strip() == "" or text.strip() not in str(error)


@pytest.mark.parametrize(
    "text",
    ["Akrep dişlisi", "x" * 60, "x\u0301\u0302\u0303\u0304", "Ölçü: 3,5 mm (±0,1)", "歯車 №2 ✓"],
)
def test_label_texts_that_pass(text):
    spec = clock_spec()
    spec["parts"][0]["label"]["text"] = text
    S.validate_spec(spec)


def test_texts_are_nfc_normalised_and_counted_after_it():
    spec = clock_spec()
    spec["title"] = "Dis\u0327li"  # s + combining cedilla -> U+015F
    spec["parts"][0]["label"]["text"] = "e\u0301" * 60  # 120 code points, 60 after NFC
    clean = S.validate_spec(spec)
    assert clean["title"] == "Di\u015fli"
    assert clean["parts"][0]["label"]["text"] == "\u00e9" * 60


def test_title_rules():
    spec = clock_spec()
    spec["title"] = "x" * 81
    refused(spec, "label", "$.title")
    spec["title"] = "x" * 80
    S.validate_spec(spec)


@pytest.mark.parametrize("anchor", ["center", "top", "bottom", "left", "right", "front", "back"])
def test_label_anchors(anchor):
    spec = clock_spec()
    spec["parts"][0]["label"]["anchor"] = anchor
    S.validate_spec(spec)


def test_bad_anchor_and_label_shape():
    spec = clock_spec()
    spec["parts"][0]["label"]["anchor"] = "middle"
    refused(spec, "schema")
    spec = clock_spec()
    spec["parts"][0]["label"] = "Taban"
    refused(spec, "schema")


# --- animations ---


@pytest.mark.parametrize(
    ("animation", "ok"),
    [
        ({"kind": "rotate", "axis": "z", "rpm": 120}, True),
        ({"kind": "rotate", "axis": "z", "rpm": -120}, True),
        ({"kind": "rotate", "axis": "z", "rpm": 0.01}, True),
        ({"kind": "rotate", "axis": "z", "rpm": 0.005}, False),
        ({"kind": "rotate", "axis": "z", "rpm": 0}, False),
        ({"kind": "rotate", "axis": "z", "rpm": 120.5}, False),
        ({"kind": "rotate", "axis": "w", "rpm": 1}, False),
        ({"kind": "oscillate", "axis": "x", "amplitude_deg": 1, "period_s": 0.5}, True),
        ({"kind": "oscillate", "axis": "x", "amplitude_deg": 90, "period_s": 60}, True),
        ({"kind": "oscillate", "axis": "x", "amplitude_deg": 0.5, "period_s": 2}, False),
        ({"kind": "oscillate", "axis": "x", "amplitude_deg": 10, "period_s": 61}, False),
        ({"kind": "spin", "axis": "x"}, False),
    ],
)
def test_animations(animation, ok):
    spec = clock_spec()
    spec["parts"][1]["animation"] = animation
    if ok:
        S.validate_spec(spec)
    else:
        with pytest.raises(S.SpecError):
            S.validate_spec(spec)


# --- extrusion profiles ---


@pytest.mark.parametrize(
    "profile",
    [
        [[0, 0], [10, 10], [10, 0], [0, 10]],  # bow tie
        [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]],  # repeated vertex
        [[0, 0], [5, 0], [10, 0], [10, 10]],  # collinear vertex
        [[0, 0], [10, 0], [5, 0]],  # folds back, zero area
        [[0, 0], [0.05, 0], [0, 0.05]],  # area < 0.01 mm^2
        [[0, 0], [10, 0], [10, 10], [5, -5], [0, 10]],  # an edge crosses another
    ],
)
def test_non_simple_profiles_are_refused(profile):
    refused(one("extrusion", {"profile": profile, "depth": 1}), "profile")


def test_profile_point_counts_and_coordinates():
    circle = [
        [100 * math.cos(2 * math.pi * i / 128), 100 * math.sin(2 * math.pi * i / 128)]
        for i in range(128)
    ]
    S.validate_spec(one("extrusion", {"profile": circle, "depth": 1}))
    refused(one("extrusion", {"profile": [*circle, [0, 0]], "depth": 1}), "schema")
    refused(one("extrusion", {"profile": [[0, 0], [1, 0]], "depth": 1}), "schema")
    refused(
        one("extrusion", {"profile": [[0, 0], [2001, 0], [0, 10]], "depth": 1}),
        "range",
        "$.parts[0].params.profile[1][0]",
    )
    clockwise = [[0, 0], [0, 10], [10, 10], [10, 0]]
    S.validate_spec(one("extrusion", {"profile": clockwise, "depth": 1}))


# --- the triangle budget ---


def test_triangle_formulas():
    assert S.triangle_count("box", {"x": 1, "y": 1, "z": 1}) == 12
    assert S.triangle_count("cylinder", {"radius": 1, "height": 1}) == 4 * 32
    assert S.triangle_count("cylinder", {"radius": 2, "height": 1, "bore_radius": 1}) == 8 * 32
    assert S.triangle_count("cone", {"radius": 1, "height": 1, "segments": 10}) == 20
    assert S.triangle_count("sphere", {"radius": 1, "segments": 64}) == 3968
    assert S.triangle_count("sphere", {"radius": 1, "segments": 8}) == 2 * 8 * 3
    assert (
        S.triangle_count(
            "torus", {"radius": 2, "tube": 1, "radial_segments": 48, "tubular_segments": 128}
        )
        == 12288
    )
    bored = {"teeth": 200, "module": 1, "thickness": 1, "bore_radius": 5}
    assert S.triangle_count("gear", bored) == 25600
    assert S.triangle_count("gear", {"teeth": 10, "module": 1, "thickness": 1}) == 640
    assert S.triangle_count("extrusion", {"profile": [[0, 0]] * 5, "depth": 1}) == 16
    assert S.GEAR_POINTS_PER_TOOTH == 16 and S.SPHERE_RINGS(10) == 5


def test_triangle_overflow_is_refused_without_tessellating():
    gear = {"teeth": 200, "module": 1, "thickness": 1, "bore_radius": 5}
    parts = [part(f"g{i}", kind="gear", params=gear) for i in range(5)]  # 128 000
    S.validate_spec(make_spec(*parts))
    refused(
        make_spec(*parts, *[part(f"h{i}", kind="gear", params=gear) for i in range(1)]),
        "triangles",
        "$.parts",
    )


# --- parsing and size ---


def test_a_single_fence_is_stripped_and_nothing_else_is_repaired():
    text = json.dumps(clock_spec())
    assert S.parse_spec(f"```json\n{text}\n```") == clock_spec()
    assert S.parse_spec(f"```\n{text}\n```\n") == clock_spec()
    for broken in (f"Here you go: {text}", f"{text} trailing", text[:-1], f"```json\n{text}"):
        with pytest.raises(S.SpecError) as exc:
            S.parse_spec(broken)
        assert exc.value.reason == "parse"


def test_oversize_output_and_spec():
    with pytest.raises(S.SpecError) as exc:
        S.parse_output(" " * (LIMITS.max_output_bytes + 1))
    assert exc.value.reason == "too_large"
    with pytest.raises(S.SpecError) as exc:
        S.validate_spec(clock_spec(), S.Limits(max_spec_bytes=200))
    assert (exc.value.reason, exc.value.path) == ("too_large", "$")
    size = len(S.canonical_json(clock_spec()).encode("utf-8"))
    S.validate_spec(clock_spec(), S.Limits(max_spec_bytes=size))


def test_deep_nesting_is_a_parse_error():
    with pytest.raises(S.SpecError) as exc:
        S.parse_output("[" * 50000 + "]" * 50000, S.Limits(max_output_bytes=10**6))
    assert exc.value.reason == "parse"


def test_errors_carry_closed_reasons_only():
    with pytest.raises(ValueError):
        S.SpecError("something_else")
    assert S.REASONS == {
        "parse",
        "too_large",
        "schema",
        "range",
        "id",
        "parent",
        "cycle",
        "depth",
        "label",
        "profile",
        "triangles",
        "patch",
    }


def test_canonical_json_and_sha():
    spec = clock_spec()
    text = S.canonical_json(spec)
    assert text == json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert ": " not in text and ", " not in text and "\\u" not in text
    reordered = json.loads(json.dumps(spec, sort_keys=False))
    assert S.spec_sha256(reordered) == S.spec_sha256(spec)

"""The Workshop part stream `friday.workshop/v1`, its validator, the triangle
budget and the patch applier `friday.workshop.patch/v1` (Phase 7 brief D3,
D4; ADR-026 decisions 3 and 7).

Pure Python: no Django import, so the geometry, the exports, the preflight
self-test and the tests share it. The limits come in as a `Limits` value
(the services build it from settings).

The model writes **data, never code**: nothing here (or anywhere in the
pack) executes, evaluates or templates what the model returned. A spec is
parsed strictly (no `NaN`/`Infinity`, no duplicate keys, a single
surrounding Markdown fence stripped and nothing else "repaired"),
checked structurally by `jsonschema` (every object rejects unknown keys)
and semantically by code (ranges, ids, parents, cycles, depth, text rules,
simple polygons, the triangle budget, the canonical size). Any violation
raises `SpecError(reason, path)`: `reason` is a closed token and `path` the
JSON path of the first problem -- never the offending value.

This module is the **single owner** of the tessellation counts
(`triangle_count` and the `GEAR_*` / `SPHERE_RINGS` constants): the
tessellator (branch 2b) imports them and only asserts that every mesh it
generates has exactly `triangle_count(kind, params)` triangles.
"""

import copy
import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass

import jsonschema

SCHEMA = "friday.workshop/v1"
PATCH_SCHEMA = "friday.workshop.patch/v1"

# The closed set of `SpecError.reason` tokens (brief D3).
REASONS = frozenset(
    {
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
)

KINDS = ("box", "cylinder", "sphere", "cone", "torus", "gear", "extrusion")
MATERIALS = (
    "steel",
    "aluminium",
    "brass",
    "copper",
    "gold",
    "wood",
    "glass",
    "rubber",
    "plastic_white",
    "plastic_black",
    "plastic_red",
    "plastic_blue",
    "plastic_green",
    "plastic_yellow",
)
ANCHORS = ("center", "top", "bottom", "left", "right", "front", "back")
AXES = ("x", "y", "z")
UPDATE_FIELDS = ("params", "transform", "parent", "material", "label", "animation")

PART_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
TITLE_MAX_CHARS = 80
MAX_COMBINING_RUN = 4

# --- the triangle budget: constants owned here (brief D3, D11) -------------

# Points per involute flank, both ends included.
GEAR_FLANK_SAMPLES = 6
# Interior points on each tip arc / each root arc.
GEAR_TIP_SAMPLES = 2
GEAR_ROOT_SAMPLES = 2
GEAR_POINTS_PER_TOOTH = 2 * GEAR_FLANK_SAMPLES + GEAR_TIP_SAMPLES + GEAR_ROOT_SAMPLES  # 16

PARAM_DEFAULTS = {
    "cylinder": {"segments": 32, "bore_radius": 0},
    "sphere": {"segments": 24},
    "cone": {"segments": 32},
    "gear": {"bore_radius": 0, "pressure_angle": 20},
}


def SPHERE_RINGS(segments):  # noqa: N802 -- the brief's name for a formula
    return max(4, segments // 2)


def with_defaults(kind, params):
    """`params` with the kind's documented defaults filled in (a new dict;
    the stored spec keeps exactly what it was given)."""
    return {**PARAM_DEFAULTS.get(kind, {}), **params}


def gear_outline_points(teeth):
    """N, the number of outline points of a gear (16 per tooth)."""
    return teeth * GEAR_POINTS_PER_TOOTH


def triangle_count(kind, params):
    """Triangles the tessellator generates for one part (brief D3 table).
    `params` must already be valid; defaults are applied here."""
    p = with_defaults(kind, params)
    if kind == "box":
        return 12
    if kind == "cylinder":
        n = p["segments"]
        return 8 * n if p["bore_radius"] > 0 else 4 * n
    if kind == "cone":
        return 2 * p["segments"]
    if kind == "sphere":
        s = p["segments"]
        return 2 * s * (SPHERE_RINGS(s) - 1)
    if kind == "torus":
        return 2 * p["radial_segments"] * p["tubular_segments"]
    if kind == "gear":
        n = gear_outline_points(p["teeth"])
        return 8 * n if p["bore_radius"] > 0 else 4 * n
    if kind == "extrusion":
        return 4 * len(p["profile"]) - 4
    raise ValueError(f"unknown kind {kind!r}")


# --- gear geometry shared with the tessellator (brief D11) -----------------


def gear_radii(params):
    """`(r_pitch, r_tip, r_root, r_base)` of a gear's (defaulted) params."""
    p = with_defaults("gear", params)
    module = p["module"]
    r_pitch = module * p["teeth"] / 2
    r_tip = r_pitch + module
    r_root = r_pitch - 1.25 * module
    r_base = r_pitch * math.cos(math.radians(p["pressure_angle"]))
    return r_pitch, r_tip, r_root, r_base


def _involute(angle):
    return math.tan(angle) - angle


def gear_tip_land(params):
    """The arc width of one tooth at the tip circle (mm): the tooth is half
    the circular pitch thick at the pitch circle, and its involute flanks
    converge towards the tip."""
    p = with_defaults("gear", params)
    r_pitch, r_tip, _, r_base = gear_radii(p)
    alpha = math.radians(p["pressure_angle"])
    alpha_tip = math.acos(min(1.0, r_base / r_tip))
    half_angle = math.pi / (2 * p["teeth"]) + _involute(alpha) - _involute(alpha_tip)
    return 2 * half_angle * r_tip


def gear_bore_max(params):
    """The largest allowed bore radius: r_root - max(0.2, 0.25 * module)."""
    _, _, r_root, _ = gear_radii(params)
    return r_root - max(0.2, 0.25 * params["module"])


# --- limits and errors ------------------------------------------------------


@dataclass(frozen=True)
class Limits:
    """The configurable caps (brief D14; services build it from settings)."""

    max_parts: int = 120
    max_depth: int = 8
    max_triangles: int = 150_000
    max_spec_bytes: int = 65_536
    max_output_bytes: int = 98_304
    max_label_chars: int = 60
    max_patch_ops: int = 50


DEFAULT_LIMITS = Limits()


class SpecError(ValueError):
    """An invalid part stream or patch: `reason` (closed, `REASONS`) and the
    JSON `path` of the first problem. The message never carries the value."""

    def __init__(self, reason, path="$"):
        if reason not in REASONS:
            raise ValueError(f"unknown spec error reason {reason!r}")
        self.reason = reason
        self.path = path
        super().__init__(f"{reason} at {path}")


class NoChange(ValueError):  # noqa: N818 -- a typed outcome, not a failure
    """A patch with no ops and no title (or whose result equals its base)."""


def _path(*parts):
    out = "$"
    for part in parts:
        out += f"[{part}]" if isinstance(part, int) else f".{part}"
    return out


# --- parsing (brief D3 "Parsing rules") --------------------------------------

_FENCE = re.compile(r"\A\s*```[A-Za-z0-9_-]*[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*\Z", re.DOTALL)


class _DuplicateKey(ValueError):
    pass


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKey(key)
        out[key] = value
    return out


def _refuse_constant(name):
    raise ValueError("non-finite constant")


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):  # 1e999 parses to inf without this
        raise ValueError("non-finite number")
    return value


def parse_output(text, limits=DEFAULT_LIMITS):
    """The raw model text -> a Python object (not yet validated). Refuses
    more than `max_output_bytes` before parsing (`too_large`) and anything
    that is not exactly one JSON document, optionally inside a single
    surrounding Markdown code fence (`parse`)."""
    if not isinstance(text, str):
        raise SpecError("parse")
    if len(text.encode("utf-8", "surrogatepass")) > limits.max_output_bytes:
        raise SpecError("too_large")
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError) as exc:
        raise SpecError("parse") from exc


def canonical_json(spec):
    """Sorted keys, no whitespace, `ensure_ascii=False` (brief D2)."""
    return json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def spec_sha256(spec):
    return hashlib.sha256(canonical_json(spec).encode("utf-8")).hexdigest()


# --- structure (jsonschema) ---------------------------------------------------

_NUMBER = {"type": "number"}
_INTEGER = {"type": "integer"}
_VEC3 = {"type": "array", "minItems": 3, "maxItems": 3, "items": _NUMBER}


def _obj(properties, required=None):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


TOP_SCHEMA = _obj(
    {
        "schema": {"const": SCHEMA},
        "title": {"type": "string"},
        "units": {"const": "mm"},
        "parts": {"type": "array", "minItems": 1, "items": {"type": "object"}},
    }
)

PART_SCHEMA = _obj(
    {
        "id": {"type": "string"},
        "kind": {"enum": list(KINDS)},
        "params": {"type": "object"},
        "parent": {"type": ["string", "null"]},
        "transform": _obj({"position": _VEC3, "rotation": _VEC3, "scale": _VEC3}),
        "material": {"enum": list(MATERIALS)},
        "label": {
            "oneOf": [
                {"type": "null"},
                _obj({"text": {"type": "string"}, "anchor": {"enum": list(ANCHORS)}}),
            ]
        },
        "animation": {
            "oneOf": [
                {"type": "null"},
                _obj({"kind": {"const": "rotate"}, "axis": {"enum": list(AXES)}, "rpm": _NUMBER}),
                _obj(
                    {
                        "kind": {"const": "oscillate"},
                        "axis": {"enum": list(AXES)},
                        "amplitude_deg": _NUMBER,
                        "period_s": _NUMBER,
                    }
                ),
            ]
        },
    }
)

PARAMS_SCHEMAS = {
    "box": _obj({"x": _NUMBER, "y": _NUMBER, "z": _NUMBER}),
    "cylinder": _obj(
        {"radius": _NUMBER, "height": _NUMBER, "segments": _INTEGER, "bore_radius": _NUMBER},
        required=["radius", "height"],
    ),
    "sphere": _obj({"radius": _NUMBER, "segments": _INTEGER}, required=["radius"]),
    "cone": _obj(
        {"radius": _NUMBER, "height": _NUMBER, "segments": _INTEGER},
        required=["radius", "height"],
    ),
    "torus": _obj(
        {
            "radius": _NUMBER,
            "tube": _NUMBER,
            "radial_segments": _INTEGER,
            "tubular_segments": _INTEGER,
        }
    ),
    "gear": _obj(
        {
            "teeth": _INTEGER,
            "module": _NUMBER,
            "thickness": _NUMBER,
            "bore_radius": _NUMBER,
            "pressure_angle": _NUMBER,
        },
        required=["teeth", "module", "thickness"],
    ),
    "extrusion": _obj(
        {
            "profile": {
                "type": "array",
                "minItems": 3,
                "maxItems": 128,
                "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": _NUMBER},
            },
            "depth": _NUMBER,
        }
    ),
}

_PART_REF = {"type": "object"}
PATCH_SCHEMA_DOC = _obj(
    {
        "schema": {"const": PATCH_SCHEMA},
        "title": {"type": ["string", "null"]},
        "ops": {
            "type": "array",
            "items": {
                "oneOf": [
                    _obj({"op": {"const": "add"}, "part": _PART_REF}),
                    _obj(
                        {
                            "op": {"const": "update"},
                            "id": {"type": "string"},
                            "set": {
                                **_obj({field: {} for field in UPDATE_FIELDS}, required=[]),
                                "minProperties": 1,
                            },
                        }
                    ),
                    _obj(
                        {
                            "op": {"const": "remove"},
                            "id": {"type": "string"},
                            "cascade": {"type": "boolean"},
                        }
                    ),
                ]
            },
        },
    }
)

_VALIDATOR = jsonschema.Draft202012Validator


def _structure(instance, schema, base_path, reason="schema"):
    """The first structural problem (deterministic: the error with the
    shortest, then lexicographically smallest, path), as a SpecError."""
    errors = list(_VALIDATOR(schema).iter_errors(instance))
    if not errors:
        return
    error = min(errors, key=lambda e: (len(e.absolute_path), [str(p) for p in e.absolute_path]))
    raise SpecError(reason, _path(*base_path, *error.absolute_path))


# --- semantic checks ----------------------------------------------------------


def _is_number(value):
    return isinstance(value, int | float) and not isinstance(value, bool)


def _finite(value, path):
    if not _is_number(value):
        raise SpecError("schema", path)
    if isinstance(value, float) and not math.isfinite(value):
        raise SpecError("range", path)


def _in_range(value, low, high, path, *, high_open=False):
    _finite(value, path)
    if value < low or value > high or (high_open and value >= high):
        raise SpecError("range", path)


def _integer(value, low, high, path):
    # A JSON integer only: jsonschema's "integer" also accepts 32.0.
    if type(value) is not int:
        raise SpecError("schema", path)
    if not low <= value <= high:
        raise SpecError("range", path)


_DISALLOWED_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def normalize_text(value, max_chars, path, *, reason="label"):
    """The text rules (brief D3) for a spec title, a label text and the build
    title: NFC first; then 1..max_chars code points of categories L, M, N,
    P, S and Zs; no mark at the start and at most 4 consecutive marks; no
    leading or trailing whitespace. Returns the normalised text."""
    if not isinstance(value, str):
        raise SpecError("schema", path)
    try:
        text = unicodedata.normalize("NFC", value)
    except (UnicodeError, ValueError) as exc:  # lone surrogates
        raise SpecError(reason, path) from exc
    if not 1 <= len(text) <= max_chars:
        raise SpecError(reason, path)
    if text != text.strip() or text[0].isspace() or text[-1].isspace():
        raise SpecError(reason, path)
    run = 0
    for index, char in enumerate(text):
        category = unicodedata.category(char)
        if category in _DISALLOWED_CATEGORIES or category[0] not in "LMNPSZ":
            raise SpecError(reason, path)
        if category[0] == "M":
            run += 1
            if index == 0 or run > MAX_COMBINING_RUN:
                raise SpecError(reason, path)
        else:
            run = 0
    return text


def _check_params(kind, params, path):
    _structure(params, PARAMS_SCHEMAS[kind], path)
    p = with_defaults(kind, params)

    def path_of(key):
        return _path(*path, key)

    if kind == "box":
        for key in ("x", "y", "z"):
            _in_range(p[key], 0.1, 2000, path_of(key))
    elif kind == "cylinder":
        _in_range(p["radius"], 0.05, 1000, path_of("radius"))
        _in_range(p["height"], 0.1, 2000, path_of("height"))
        _integer(p["segments"], 8, 96, path_of("segments"))
        _in_range(p["bore_radius"], 0, p["radius"], path_of("bore_radius"), high_open=True)
    elif kind == "sphere":
        _in_range(p["radius"], 0.05, 1000, path_of("radius"))
        _integer(p["segments"], 8, 64, path_of("segments"))
    elif kind == "cone":
        _in_range(p["radius"], 0.05, 1000, path_of("radius"))
        _in_range(p["height"], 0.1, 2000, path_of("height"))
        _integer(p["segments"], 8, 96, path_of("segments"))
    elif kind == "torus":
        _in_range(p["radius"], 0.1, 1000, path_of("radius"))
        _in_range(p["tube"], 0.05, p["radius"], path_of("tube"), high_open=True)
        _integer(p["radial_segments"], 6, 48, path_of("radial_segments"))
        _integer(p["tubular_segments"], 8, 128, path_of("tubular_segments"))
    elif kind == "gear":
        _integer(p["teeth"], 8, 200, path_of("teeth"))
        _in_range(p["module"], 0.2, 20, path_of("module"))
        _in_range(p["thickness"], 0.1, 500, path_of("thickness"))
        _finite(p["pressure_angle"], path_of("pressure_angle"))
        if p["pressure_angle"] not in (14.5, 20):
            raise SpecError("range", path_of("pressure_angle"))
        bore = p["bore_radius"]
        _finite(bore, path_of("bore_radius"))
        if bore != 0:
            _in_range(bore, 0.1, gear_bore_max(p), path_of("bore_radius"))
        if gear_tip_land(p) < 0.05 * p["module"]:
            raise SpecError("range", path_of("teeth"))
    elif kind == "extrusion":
        _in_range(p["depth"], 0.1, 2000, path_of("depth"))
        for index, point in enumerate(p["profile"]):
            for axis, value in enumerate(point):
                _in_range(value, -2000, 2000, _path(*path, "profile", index, axis))
        _check_simple_polygon(p["profile"], _path(*path, "profile"))


def _orientation(a, b, c):
    value = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return (value > 0) - (value < 0)


def _on_segment(a, b, c):
    """c, collinear with a-b, lies within the segment's bounding box."""
    return min(a[0], b[0]) <= c[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])


def _segments_touch(a, b, c, d):
    o1, o2 = _orientation(a, b, c), _orientation(a, b, d)
    o3, o4 = _orientation(c, d, a), _orientation(c, d, b)
    if o1 != o2 and o3 != o4:
        return True
    return (
        (o1 == 0 and _on_segment(a, b, c))
        or (o2 == 0 and _on_segment(a, b, d))
        or (o3 == 0 and _on_segment(c, d, a))
        or (o4 == 0 and _on_segment(c, d, b))
    )


def polygon_area(points):
    """Signed shoelace area (positive = counter-clockwise)."""
    total = 0.0
    for index, (x1, y1) in enumerate(points):
        x2, y2 = points[(index + 1) % len(points)]
        total += x1 * y2 - x2 * y1
    return total / 2


def _check_simple_polygon(points, path):
    """A simple polygon (brief D3): no repeated vertex, no three consecutive
    collinear vertices (a straight-through or folded-back vertex would give
    the tessellator a zero-area ear), no two non-adjacent edges touching,
    area >= 0.01 mm^2. The orientation is the tessellator's to normalise."""
    count = len(points)
    if len({(x, y) for x, y in points}) != count:
        raise SpecError("profile", path)
    for i in range(count):
        if _orientation(points[i - 1], points[i], points[(i + 1) % count]) == 0:
            raise SpecError("profile", path)
    edges = [(points[i], points[(i + 1) % count]) for i in range(count)]
    for i in range(count):
        for j in range(i + 2, count):
            if i == 0 and j == count - 1:
                continue  # adjacent through the closing vertex
            if _segments_touch(*edges[i], *edges[j]):
                raise SpecError("profile", path)
    if abs(polygon_area(points)) < 0.01:
        raise SpecError("profile", path)


def _check_transform(transform, path):
    bounds = {"position": (-5000, 5000), "rotation": (-360, 360), "scale": (0.01, 100)}
    for key, (low, high) in bounds.items():
        for axis, value in enumerate(transform[key]):
            _in_range(value, low, high, _path(*path, key, axis))


def _check_animation(animation, path):
    if animation is None:
        return
    if animation["kind"] == "rotate":
        rpm = animation["rpm"]
        _in_range(rpm, -120, 120, _path(*path, "rpm"))
        if abs(rpm) < 0.01:
            raise SpecError("range", _path(*path, "rpm"))
    else:
        _in_range(animation["amplitude_deg"], 1, 90, _path(*path, "amplitude_deg"))
        _in_range(animation["period_s"], 0.5, 60, _path(*path, "period_s"))


def _check_part(part, index, limits):
    base = ("parts", index)
    _structure(part, PART_SCHEMA, base)
    if not PART_ID.match(part["id"]):
        raise SpecError("id", _path(*base, "id"))
    _check_params(part["kind"], part["params"], (*base, "params"))
    _check_transform(part["transform"], (*base, "transform"))
    label = part["label"]
    if label is not None:
        label["text"] = normalize_text(
            label["text"], limits.max_label_chars, _path(*base, "label", "text")
        )
    _check_animation(part["animation"], (*base, "animation"))


def _check_tree(parts, limits):
    index_of = {}
    for index, part in enumerate(parts):
        if part["id"] in index_of:
            raise SpecError("id", _path("parts", index, "id"))
        index_of[part["id"]] = index
    parent_of = {}
    for index, part in enumerate(parts):
        parent = part["parent"]
        if parent is None:
            continue
        if parent not in index_of:
            raise SpecError("parent", _path("parts", index, "parent"))
        parent_of[part["id"]] = parent
    depth_of = {}
    for index, part in enumerate(parts):
        chain, node = [], part["id"]
        while node in parent_of and node not in depth_of:
            if node in chain:
                raise SpecError("cycle", _path("parts", index, "parent"))
            chain.append(node)
            node = parent_of[node]
        depth = depth_of.get(node, 0)
        for name in reversed(chain):
            depth += 1
            depth_of[name] = depth
        depth_of.setdefault(part["id"], 0)
        # Depth = the number of ancestors (a top-level part is 0).
        if depth_of[part["id"]] > limits.max_depth:
            raise SpecError("depth", _path("parts", index, "parent"))


def _without_negative_zero(value):
    """`value` with every float equal to zero replaced by `0.0`. Postgres
    `jsonb` has no negative zero (`'[-0.0]'::jsonb` reads back `[0.0]`), so
    a `-0.0` kept here would make the stored `spec_sha256` differ from the
    hash of the row read back."""
    if isinstance(value, dict):
        return {key: _without_negative_zero(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_negative_zero(item) for item in value]
    if isinstance(value, float) and value == 0:
        return 0.0
    return value


def validate_spec(spec, limits=DEFAULT_LIMITS):
    """A parsed part stream -> the validated spec (a deep copy with every
    text NFC-normalised and every `-0.0` made `0.0`; nothing else is filled
    in or repaired). Raises `SpecError` for the first problem."""
    spec = _without_negative_zero(copy.deepcopy(spec))
    _structure(spec, TOP_SCHEMA, ())
    spec["title"] = normalize_text(spec["title"], TITLE_MAX_CHARS, _path("title"))
    parts = spec["parts"]
    if len(parts) > limits.max_parts:
        raise SpecError("range", _path("parts"))
    for index, part in enumerate(parts):
        _check_part(part, index, limits)
    _check_tree(parts, limits)
    triangles = 0
    for part in parts:
        triangles += triangle_count(part["kind"], part["params"])
        if triangles > limits.max_triangles:
            raise SpecError("triangles", _path("parts"))
    if len(canonical_json(spec).encode("utf-8")) > limits.max_spec_bytes:
        raise SpecError("too_large")
    return spec


def spec_triangles(spec):
    return sum(triangle_count(part["kind"], part["params"]) for part in spec["parts"])


def parse_spec(text, limits=DEFAULT_LIMITS):
    """Raw model text -> a validated spec (parse + validate)."""
    return validate_spec(parse_output(text, limits), limits)


# --- the patch applier (brief D4) --------------------------------------------


def _subtree(parts, root_id):
    ids = {root_id}
    changed = True
    while changed:
        changed = False
        for part in parts:
            if part["parent"] in ids and part["id"] not in ids:
                ids.add(part["id"])
                changed = True
    return ids


def apply_patch(spec, patch, limits=DEFAULT_LIMITS):
    """Apply a parsed `friday.workshop.patch/v1` to a copy of a valid spec
    and validate the whole result (D3). Returns the new spec. Raises
    `SpecError` (reason `patch` for the patch's own shape and op rules, the
    D3 reasons for the result) or `NoChange`."""
    _structure(patch, PATCH_SCHEMA_DOC, (), reason="patch")
    ops = patch["ops"]
    if len(ops) > limits.max_patch_ops:
        raise SpecError("patch", _path("ops"))
    if not ops and patch["title"] is None:
        raise NoChange("The patch has no ops and no title.")
    result = copy.deepcopy(spec)
    parts = result["parts"]
    for index, op in enumerate(ops):
        here = ("ops", index)
        ids = [part["id"] for part in parts]
        if op["op"] == "add":
            new_id = op["part"].get("id")
            if new_id in ids:
                raise SpecError("patch", _path(*here, "part", "id"))
            parts.append(copy.deepcopy(op["part"]))
        elif op["op"] == "update":
            if op["id"] not in ids:
                raise SpecError("patch", _path(*here, "id"))
            target = parts[ids.index(op["id"])]
            for field, value in op["set"].items():
                target[field] = copy.deepcopy(value)
        else:
            if op["id"] not in ids:
                raise SpecError("patch", _path(*here, "id"))
            doomed = _subtree(parts, op["id"])
            if len(doomed) > 1 and not op["cascade"]:
                raise SpecError("patch", _path(*here, "cascade"))
            parts[:] = [part for part in parts if part["id"] not in doomed]
    if patch["title"] is not None:
        result["title"] = patch["title"]
    result = validate_spec(result, limits)
    if canonical_json(result) == canonical_json(spec):
        raise NoChange("The patch changes nothing.")
    return result


def parse_patch(text, limits=DEFAULT_LIMITS):
    """Raw model text -> a parsed (not yet applied) patch."""
    return parse_output(text, limits)

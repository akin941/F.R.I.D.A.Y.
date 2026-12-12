"""The Workshop tessellator (Phase 7 brief D11; ADR-026 decision 4).

Pure Python, standard library `math` and `struct` only, no Django import:
a validated spec (`spec.validate_spec`) -> per-part triangle meshes in each
part's local space (`meshes`), world transforms (`transforms`), the binary
STL (`stl`). The stage renders exactly these meshes and the STL is written
from the same ones, so the picture and the printable file cannot disagree.

`GEOMETRY_VERSION` is part of the mesh cache key: changing any formula
here (or a constant it imports from `spec.py`) bumps it.
"""

from dataclasses import dataclass

from apps.modules.workshop.geometry.meshes import KIND_MESHES
from apps.modules.workshop.spec import triangle_count

GEOMETRY_VERSION = 1

# Anchor -> the point of the part's local bounding box a label sits at
# (per axis: -1 min, 0 centre, 1 max). Z is up (a plate's "top" is +Z);
# "front" faces -Y (towards a viewer looking along +Y), "back" +Y.
ANCHOR_POINTS = {
    "center": (0, 0, 0),
    "top": (0, 0, 1),
    "bottom": (0, 0, -1),
    "left": (-1, 0, 0),
    "right": (1, 0, 0),
    "front": (0, -1, 0),
    "back": (0, 1, 0),
}


class GeometryError(RuntimeError):
    """The tessellator broke its own contract (a count mismatch): a bug,
    never a property of the spec."""


@dataclass(frozen=True)
class PartMesh:
    id: str
    positions: list  # flat [x, y, z, ...] floats, local space (mm)
    indices: list  # flat, three per triangle, counter-clockwise from outside
    bbox: tuple  # ((min x, y, z), (max x, y, z)), local space
    label_anchor: tuple | None  # a real vertex of this mesh, or None

    @property
    def triangle_count(self):
        return len(self.indices) // 3

    @property
    def vertex_count(self):
        return len(self.positions) // 3


def bounding_box(positions):
    xs, ys, zs = positions[0::3], positions[1::3], positions[2::3]
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def label_anchor(positions, bbox, anchor):
    """The vertex nearest the anchor point of the local bounding box (the
    lowest index on a tie), so a label never floats in empty space."""
    low, high = bbox
    target = [
        (lo + hi) / 2 + side * (hi - lo) / 2
        for lo, hi, side in zip(low, high, ANCHOR_POINTS[anchor], strict=True)
    ]
    tx, ty, tz = target
    best, best_distance = 0, None
    for index in range(len(positions) // 3):
        dx = positions[3 * index] - tx
        dy = positions[3 * index + 1] - ty
        dz = positions[3 * index + 2] - tz
        distance = dx * dx + dy * dy + dz * dz
        if best_distance is None or distance < best_distance:
            best, best_distance = index, distance
    return tuple(positions[3 * best : 3 * best + 3])


def part_mesh(part):
    """One validated part -> its `PartMesh`."""
    positions, indices = KIND_MESHES[part["kind"]](part["params"])
    expected = triangle_count(part["kind"], part["params"])
    if len(indices) != 3 * expected:
        raise GeometryError(f"{part['kind']}: {len(indices) // 3} triangles, expected {expected}")
    bbox = bounding_box(positions)
    label = part["label"]
    anchor = label_anchor(positions, bbox, label["anchor"]) if label else None
    return PartMesh(part["id"], positions, indices, bbox, anchor)


def tessellate(spec):
    """Every part of a validated spec, in spec order."""
    return [part_mesh(part) for part in spec["parts"]]

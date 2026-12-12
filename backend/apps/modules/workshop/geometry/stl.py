"""The binary STL export (Phase 7 brief D11): an 80-byte header
`b"Friday Workshop STL v1"` padded with zeros (never the build title or any
other spec text), the little-endian triangle count, then 50 bytes per
triangle (facet normal, three vertices, a zero attribute word). One file
per version, every part's mesh concatenated with its world transform baked
in; animations are ignored (rest pose). Built in memory: `84 + 50 x
triangles` bytes, at most `84 + 50 x WORKSHOP_MAX_TRIANGLES`."""

import math
import struct

from apps.modules.workshop.geometry import tessellate
from apps.modules.workshop.geometry.transforms import apply, world_matrices

HEADER = b"Friday Workshop STL v1".ljust(80, b"\0")
_FACET = struct.Struct("<12fH")


def stl_size(triangles):
    return 84 + 50 * triangles


def _normal(a, b, c):
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length == 0:
        return 0.0, 0.0, 0.0
    return nx / length, ny / length, nz / length


def write_stl(spec, meshes=None):
    """The binary STL bytes of a validated spec (world space, mm)."""
    meshes = tessellate(spec) if meshes is None else meshes
    worlds = world_matrices(spec)
    total = sum(mesh.triangle_count for mesh in meshes)
    out = bytearray(stl_size(total))
    out[:80] = HEADER
    struct.pack_into("<I", out, 80, total)
    offset = 84
    pack = _FACET.pack_into
    for mesh in meshes:
        matrix = worlds[mesh.id]
        p = mesh.positions
        world = [apply(matrix, p[i], p[i + 1], p[i + 2]) for i in range(0, len(p), 3)]
        idx = mesh.indices
        for t in range(0, len(idx), 3):
            a, b, c = world[idx[t]], world[idx[t + 1]], world[idx[t + 2]]
            pack(out, offset, *_normal(a, b, c), *a, *b, *c, 0)
            offset += 50
    return bytes(out)

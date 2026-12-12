"""World transforms (Phase 7 brief D11): a part's matrix is `T * R * S`
with `R = Rx * Ry * Rz` for its `rotation` (degrees) -- exactly what
three's `Matrix4.makeRotationFromEuler` builds for Euler order `XYZ` inside
`Object3D.matrix` -- composed down the parent chain (`world = parent_world
* local`). Matrices are row-major 4x4 nested tuples; no dependency."""

import math

IDENTITY = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))


def multiply(a, b):
    return tuple(
        tuple(sum(a[row][k] * b[k][col] for k in range(4)) for col in range(4)) for row in range(4)
    )


def local_matrix(transform):
    """`T * Rx * Ry * Rz * S` of one part's `transform`."""
    (px, py, pz) = transform["position"]
    ax, ay, az = (math.radians(value) for value in transform["rotation"])
    sx, sy, sz = transform["scale"]
    a, b = math.cos(ax), math.sin(ax)
    c, d = math.cos(ay), math.sin(ay)
    e, f = math.cos(az), math.sin(az)
    # Rx * Ry * Rz (three's makeRotationFromEuler, order XYZ).
    r = (
        (c * e, -c * f, d),
        (a * f + b * e * d, a * e - b * f * d, -b * c),
        (b * f - a * e * d, b * e + a * f * d, a * c),
    )
    return (
        (r[0][0] * sx, r[0][1] * sy, r[0][2] * sz, float(px)),
        (r[1][0] * sx, r[1][1] * sy, r[1][2] * sz, float(py)),
        (r[2][0] * sx, r[2][1] * sy, r[2][2] * sz, float(pz)),
        (0.0, 0.0, 0.0, 1.0),
    )


def world_matrices(spec):
    """`{part id: world matrix}` for a valid spec (parents may come after
    their children in `parts`; the validator has refused cycles)."""
    parts = {part["id"]: part for part in spec["parts"]}
    out = {}

    def resolve(part_id):
        chain = []
        node = part_id
        while node is not None and node not in out:
            chain.append(node)
            node = parts[node]["parent"]
        matrix = IDENTITY if node is None else out[node]
        for name in reversed(chain):
            matrix = multiply(matrix, local_matrix(parts[name]["transform"]))
            out[name] = matrix
        return out[part_id]

    for part_id in parts:
        resolve(part_id)
    return out


def apply(matrix, x, y, z):
    m0, m1, m2 = matrix[0], matrix[1], matrix[2]
    return (
        m0[0] * x + m0[1] * y + m0[2] * z + m0[3],
        m1[0] * x + m1[1] * y + m1[2] * z + m1[3],
        m2[0] * x + m2[1] * y + m2[2] * z + m2[3],
    )

import type { Vec3, WorkshopMesh, WorkshopMeshPart } from "@/lib/workshop/types";

/**
 * Test-only builders for the mesh endpoint's body (base64 little-endian
 * Float32/Uint32), as the backend writes it. Not imported by app code.
 */

function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

export function f32(values: number[]): string {
  const view = new DataView(new ArrayBuffer(values.length * 4));
  values.forEach((value, i) => view.setFloat32(i * 4, value, true));
  return toBase64(new Uint8Array(view.buffer));
}

export function u32(values: number[]): string {
  const view = new DataView(new ArrayBuffer(values.length * 4));
  values.forEach((value, i) => view.setUint32(i * 4, value, true));
  return toBase64(new Uint8Array(view.buffer));
}

/** One mesh part from raw positions/indices (counts derived unless overridden). */
export function meshPart(
  id: string,
  positions: number[],
  indices: number[],
  overrides: Partial<WorkshopMeshPart> = {},
): WorkshopMeshPart {
  const xs = positions.filter((_, i) => i % 3 === 0);
  const ys = positions.filter((_, i) => i % 3 === 1);
  const zs = positions.filter((_, i) => i % 3 === 2);
  const finite = (list: number[]) => list.filter(Number.isFinite);
  const min = (list: number[]) => (finite(list).length ? Math.min(...finite(list)) : 0);
  const max = (list: number[]) => (finite(list).length ? Math.max(...finite(list)) : 0);
  const bbox: [Vec3, Vec3] = [
    [min(xs), min(ys), min(zs)],
    [max(xs), max(ys), max(zs)],
  ];
  return {
    id,
    positions: f32(positions),
    indices: u32(indices),
    vertex_count: positions.length / 3,
    triangle_count: indices.length / 3,
    label_anchor: positions.length >= 3 ? [positions[0]!, positions[1]!, positions[2]!] : null,
    bbox,
    ...overrides,
  };
}

/** A unit tetrahedron around `center`: 4 vertices, 4 triangles. */
export function tetra(id: string, center: Vec3 = [0, 0, 0], size = 1): WorkshopMeshPart {
  const [cx, cy, cz] = center;
  const s = size;
  return meshPart(
    id,
    [cx, cy, cz + s, cx + s, cy, cz, cx - s, cy + s, cz, cx - s, cy - s, cz],
    [0, 1, 2, 0, 2, 3, 0, 3, 1, 1, 3, 2],
  );
}

export function meshBody(parts: WorkshopMeshPart[]): WorkshopMesh {
  return {
    geometry_version: 1,
    parts,
    totals: {
      parts: parts.length,
      vertices: parts.reduce((n, p) => n + p.vertex_count, 0),
      triangles: parts.reduce((n, p) => n + p.triangle_count, 0),
    },
  };
}

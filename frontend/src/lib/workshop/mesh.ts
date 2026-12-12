import type { Vec3, WorkshopMesh, WorkshopMeshPart } from "@/lib/workshop/types";

/**
 * The stage's guard pass (Phase 7 brief D12): the server's mesh body is
 * decoded into typed arrays -- numbers only -- and checked before any of it
 * reaches three. A part with a non-finite coordinate, an index outside its
 * vertex range, a malformed buffer or counts that disagree is skipped (the
 * stage lists it as "Parça gösterilemedi"); a scene over the triangle cap
 * is refused whole. Nothing here builds a Blob, an object URL or HTML.
 */

/** The installation's ceiling when the status probe did not say (D14). */
export const DEFAULT_MAX_TRIANGLES = 150_000;
/** Above the largest configurable cap (D6: 500 000), whatever the status says. */
export const HARD_MAX_TRIANGLES = 500_000;

export interface DecodedPart {
  id: string;
  positions: Float32Array;
  indices: Uint32Array;
  vertexCount: number;
  triangleCount: number;
  labelAnchor: Vec3 | null;
  bbox: [Vec3, Vec3];
}

export type SkipReason = "buffer" | "non_finite" | "index" | "count" | "bbox";

export interface DecodedMesh {
  parts: DecodedPart[];
  skipped: { id: string; reason: SkipReason }[];
  triangles: number;
}

export class MeshRefused extends Error {
  constructor(public reason: "triangles" | "shape") {
    super(`mesh refused: ${reason}`);
    this.name = "MeshRefused";
  }
}

/** base64 -> bytes; null when it is not base64. */
export function decodeBase64(value: unknown): Uint8Array | null {
  if (typeof value !== "string" || !/^[A-Za-z0-9+/]*={0,2}$/.test(value) || value.length % 4 !== 0) {
    return null;
  }
  let binary: string;
  try {
    binary = atob(value);
  } catch {
    return null;
  }
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

/** Little-endian Float32 values, whatever the platform's byte order. */
export function readFloat32LE(bytes: Uint8Array): Float32Array | null {
  if (bytes.length % 4 !== 0) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const out = new Float32Array(bytes.length / 4);
  for (let i = 0; i < out.length; i += 1) out[i] = view.getFloat32(i * 4, true);
  return out;
}

export function readUint32LE(bytes: Uint8Array): Uint32Array | null {
  if (bytes.length % 4 !== 0) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const out = new Uint32Array(bytes.length / 4);
  for (let i = 0; i < out.length; i += 1) out[i] = view.getUint32(i * 4, true);
  return out;
}

function finiteVec3(value: unknown): value is Vec3 {
  return (
    Array.isArray(value) &&
    value.length === 3 &&
    value.every((n) => typeof n === "number" && Number.isFinite(n))
  );
}

/** The base64 length of `bytes` bytes (padded). */
function base64Length(bytes: number): number {
  return 4 * Math.ceil(bytes / 3);
}

function decodePart(part: WorkshopMeshPart): DecodedPart | SkipReason {
  if (typeof part.positions !== "string" || typeof part.indices !== "string") return "buffer";
  // The declared counts fix each buffer's size (12 bytes a vertex, 12 a
  // triangle): a buffer of any other length is skipped before anything is
  // decoded or allocated for it.
  const declaredVertices = part.vertex_count;
  const declaredTriangles = part.triangle_count;
  if (
    !Number.isSafeInteger(declaredVertices) ||
    !Number.isSafeInteger(declaredTriangles) ||
    declaredVertices <= 0 ||
    declaredTriangles <= 0 ||
    part.positions.length !== base64Length(declaredVertices * 12) ||
    part.indices.length !== base64Length(declaredTriangles * 12)
  ) {
    return "count";
  }
  const posBytes = decodeBase64(part.positions);
  const idxBytes = decodeBase64(part.indices);
  if (!posBytes || !idxBytes) return "buffer";
  if (posBytes.length !== declaredVertices * 12 || idxBytes.length !== declaredTriangles * 12) {
    return "count";
  }
  const positions = readFloat32LE(posBytes);
  const indices = readUint32LE(idxBytes);
  if (!positions || !indices || positions.length % 3 !== 0 || indices.length % 3 !== 0) return "buffer";
  const vertexCount = positions.length / 3;
  const triangleCount = indices.length / 3;
  if (vertexCount === 0 || triangleCount === 0) return "count";
  if (part.vertex_count !== vertexCount || part.triangle_count !== triangleCount) return "count";
  for (let i = 0; i < positions.length; i += 1) {
    if (!Number.isFinite(positions[i]!)) return "non_finite";
  }
  for (let i = 0; i < indices.length; i += 1) {
    if (indices[i]! >= vertexCount) return "index";
  }
  if (!Array.isArray(part.bbox) || !finiteVec3(part.bbox[0]) || !finiteVec3(part.bbox[1])) return "bbox";
  const anchor = part.label_anchor;
  if (anchor !== null && !finiteVec3(anchor)) return "non_finite";
  return {
    id: part.id,
    positions,
    indices,
    vertexCount,
    triangleCount,
    labelAnchor: anchor,
    bbox: [part.bbox[0], part.bbox[1]],
  };
}

/**
 * Decode and guard a mesh body. `maxTriangles` is the status probe's
 * `caps.max_triangles` (never above `HARD_MAX_TRIANGLES`).
 */
export function decodeMesh(body: WorkshopMesh, maxTriangles = DEFAULT_MAX_TRIANGLES): DecodedMesh {
  if (!body || !Array.isArray(body.parts)) throw new MeshRefused("shape");
  const cap = Math.min(
    Number.isSafeInteger(maxTriangles) && maxTriangles > 0 ? maxTriangles : DEFAULT_MAX_TRIANGLES,
    HARD_MAX_TRIANGLES,
  );
  // The declared total first: a body that says it is over the cap is not decoded at all.
  const declared = body.parts.reduce(
    (sum, part) => sum + (Number.isSafeInteger(part?.triangle_count) ? part.triangle_count : 0),
    0,
  );
  if (declared > cap) throw new MeshRefused("triangles");
  const parts: DecodedPart[] = [];
  const skipped: DecodedMesh["skipped"] = [];
  const seen = new Set<string>();
  let triangles = 0;
  for (const part of body.parts) {
    const partId = typeof part?.id === "string" ? part.id : "";
    if (!partId || seen.has(partId)) {
      skipped.push({ id: partId, reason: "buffer" });
      continue;
    }
    seen.add(partId);
    const decoded = decodePart(part);
    if (typeof decoded === "string") {
      skipped.push({ id: partId, reason: decoded });
      continue;
    }
    triangles += decoded.triangleCount;
    if (triangles > cap) throw new MeshRefused("triangles");
    parts.push(decoded);
  }
  return { parts, skipped, triangles };
}

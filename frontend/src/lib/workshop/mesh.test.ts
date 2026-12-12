import { describe, expect, it } from "vitest";
import {
  HARD_MAX_TRIANGLES,
  MeshRefused,
  decodeBase64,
  decodeMesh,
  readFloat32LE,
  readUint32LE,
} from "@/lib/workshop/mesh";
import { f32, meshBody, meshPart, tetra, u32 } from "@/lib/workshop/test-helpers";

// Phase 7 D12: the stage's guard pass -- decoding of the mesh endpoint's
// base64 LE buffers, and every check that runs before three sees a number.

describe("decoding", () => {
  it("reads little-endian Float32 and Uint32 buffers", () => {
    expect([...readFloat32LE(decodeBase64(f32([1.5, -2, 1e-3]))!)!]).toEqual([
      1.5,
      -2,
      Math.fround(1e-3),
    ]);
    expect([...readUint32LE(decodeBase64(u32([0, 1, 4294967295]))!)!]).toEqual([0, 1, 4294967295]);
  });

  it("refuses what is not base64 or not a whole number of words", () => {
    expect(decodeBase64("not base64!")).toBeNull();
    expect(decodeBase64("abc")).toBeNull();
    expect(decodeBase64(42)).toBeNull();
    expect(readFloat32LE(new Uint8Array(5))).toBeNull();
  });

  it("decodes a valid body into typed arrays", () => {
    const decoded = decodeMesh(meshBody([tetra("a"), tetra("b", [5, 0, 0])]));
    expect(decoded.parts.map((p) => p.id)).toEqual(["a", "b"]);
    expect(decoded.parts[0]!.positions).toBeInstanceOf(Float32Array);
    expect(decoded.parts[0]!.indices).toBeInstanceOf(Uint32Array);
    expect(decoded.triangles).toBe(8);
    expect(decoded.skipped).toEqual([]);
  });
});

describe("the guard", () => {
  it.each([
    ["NaN", Number.NaN],
    ["Infinity", Number.POSITIVE_INFINITY],
    ["-Infinity", Number.NEGATIVE_INFINITY],
  ])("skips a part with a %s coordinate and keeps the rest", (_name, bad) => {
    const broken = meshPart("broken", [0, 0, 0, 1, 0, 0, 0, bad, 0], [0, 1, 2]);
    const decoded = decodeMesh(meshBody([tetra("ok"), broken]));
    expect(decoded.parts.map((p) => p.id)).toEqual(["ok"]);
    expect(decoded.skipped).toEqual([{ id: "broken", reason: "non_finite" }]);
  });

  it("skips a part whose index points past its vertices", () => {
    const decoded = decodeMesh(meshBody([meshPart("far", [0, 0, 0, 1, 0, 0, 0, 1, 0], [0, 1, 3])]));
    expect(decoded.parts).toEqual([]);
    expect(decoded.skipped).toEqual([{ id: "far", reason: "index" }]);
  });

  it("skips a part whose declared counts disagree with its buffers", () => {
    const part = { ...tetra("lying"), triangle_count: 3 };
    expect(decodeMesh(meshBody([part])).skipped).toEqual([{ id: "lying", reason: "count" }]);
  });

  it("skips a part whose index buffer is not triangle_count * 12 bytes, before decoding it", () => {
    const base = tetra("short");
    // One triangle (12 bytes) more than the declared four.
    const longer = { ...base, indices: u32([0, 1, 2, 0, 2, 3, 0, 3, 1, 1, 3, 2, 0, 1, 3]) };
    const atob = globalThis.atob;
    let decodes = 0;
    globalThis.atob = (value: string) => {
      decodes += 1;
      return atob(value);
    };
    try {
      expect(decodeMesh(meshBody([longer])).skipped).toEqual([{ id: "short", reason: "count" }]);
      expect(decodes).toBe(0);
    } finally {
      globalThis.atob = atob;
    }
    // The untouched part still decodes.
    expect(decodeMesh(meshBody([base])).skipped).toEqual([]);
  });

  it("skips non-finite bounds or a malformed label anchor", () => {
    const bbox = { ...tetra("box"), bbox: [[0, 0, 0], [1, Number.NaN, 1]] as never };
    const anchor = { ...tetra("anchor"), label_anchor: [0, 0] as never };
    expect(decodeMesh(meshBody([bbox, anchor])).skipped).toEqual([
      { id: "box", reason: "bbox" },
      { id: "anchor", reason: "non_finite" },
    ]);
  });

  it("skips a duplicate id", () => {
    expect(decodeMesh(meshBody([tetra("a"), tetra("a")])).skipped).toEqual([{ id: "a", reason: "buffer" }]);
  });

  it("refuses a scene over the triangle cap before decoding it", () => {
    const body = meshBody([tetra("a"), tetra("b")]);
    expect(() => decodeMesh(body, 7)).toThrow(MeshRefused);
    expect(decodeMesh(body, 8).triangles).toBe(8);
  });

  it("re-checks the decoded total even when the declared counts lie low", () => {
    const lying = { ...tetra("a"), triangle_count: 0 };
    // Counts disagree, so the part is skipped -- it never reaches the stage.
    expect(decodeMesh(meshBody([lying]), 1).parts).toEqual([]);
  });

  it("never lets the status probe raise the cap above the hard ceiling", () => {
    const huge = { ...tetra("a"), triangle_count: HARD_MAX_TRIANGLES + 1 };
    expect(() => decodeMesh(meshBody([huge]), Number.MAX_SAFE_INTEGER)).toThrow(MeshRefused);
  });

  it("refuses a body without parts", () => {
    expect(() => decodeMesh({} as never)).toThrow(MeshRefused);
  });
});

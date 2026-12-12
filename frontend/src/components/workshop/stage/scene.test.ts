import { readFileSync } from "node:fs";
import path from "node:path";
import * as THREE from "three";
import { describe, expect, it } from "vitest";
import {
  applyAnimation,
  applyExplode,
  applySelection,
  buildAssembly,
  fitCamera,
  labelWorldPosition,
  placeLabels,
} from "@/components/workshop/stage/scene";
import { decodeMesh } from "@/lib/workshop/mesh";
import { meshBody, meshPart, tetra } from "@/lib/workshop/test-helpers";
import type { Vec3, WorkshopPart, WorkshopSpec } from "@/lib/workshop/types";

// Phase 7 D11/D12: the stage's transforms against the backend's golden
// fixtures (branch 2b writes them, this branch consumes them): three's
// matrixWorld down the parent chain (T · Rx·Ry·Rz · S, Euler XYZ) must
// land every sampled local vertex on its expected world position within
// the fixture's tolerance (1e-4 mm).

const FIXTURES = path.resolve(__dirname, "../../../../../backend/apps/modules/workshop/tests/fixtures");

interface Golden {
  euler_order: string;
  tolerance_mm: number;
  spec: WorkshopSpec;
  samples: { part: string; vertex: number; local: Vec3; world: Vec3 }[];
}

function load(name: string): Golden {
  return JSON.parse(readFileSync(path.join(FIXTURES, `${name}.json`), "utf8")) as Golden;
}

/** One fake mesh per part holding its sampled local vertices (plus a triangle). */
function sampleMeshes(golden: Golden) {
  const parts = golden.spec.parts.map((part) => {
    const locals = golden.samples.filter((s) => s.part === part.id).map((s) => s.local);
    const positions = [...locals.flat(), 0, 0, 0, 1, 0, 0, 0, 1, 0];
    const n = positions.length / 3;
    return meshPart(part.id, positions, [n - 3, n - 2, n - 1]);
  });
  return decodeMesh(meshBody(parts), 1_000_000);
}

describe.each(["golden_clock", "golden_chain"])("%s", (name) => {
  const golden = load(name);

  it("is the Euler order the stage uses", () => {
    expect(golden.euler_order).toBe("XYZ");
    expect(golden.samples.length).toBeGreaterThanOrEqual(10);
  });

  it("lands every sample on its world position (three matrixWorld, 1e-4 mm)", () => {
    const decoded = sampleMeshes(golden);
    expect(decoded.skipped).toEqual([]);
    const assembly = buildAssembly(golden.spec, decoded.parts);
    assembly.root.updateMatrixWorld(true);
    const v = new THREE.Vector3();
    for (const sample of golden.samples) {
      const mesh = assembly.parts.get(sample.part)!.mesh!;
      v.set(...sample.local).applyMatrix4(mesh.matrixWorld);
      for (let axis = 0; axis < 3; axis += 1) {
        expect(
          Math.abs(v.getComponent(axis) - sample.world[axis]!),
          `${sample.part}#${sample.vertex} axis ${axis}`,
        ).toBeLessThanOrEqual(golden.tolerance_mm);
      }
    }
  });

  it("keeps the rest pose under a zero teardown and a stopped animation", () => {
    const decoded = sampleMeshes(golden);
    const assembly = buildAssembly(golden.spec, decoded.parts);
    applyExplode(assembly, 0);
    applyAnimation(assembly, 0);
    const sample = golden.samples[0]!;
    const v = new THREE.Vector3(...sample.local).applyMatrix4(assembly.parts.get(sample.part)!.mesh!.matrixWorld);
    expect(v.distanceTo(new THREE.Vector3(...sample.world))).toBeLessThanOrEqual(golden.tolerance_mm);
  });
});

function part(id: string, overrides: Partial<WorkshopPart> = {}): WorkshopPart {
  return {
    id,
    kind: "box",
    params: { x: 1, y: 1, z: 1 },
    parent: null,
    transform: { position: [0, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] },
    material: "steel",
    label: null,
    animation: null,
    ...overrides,
  };
}

function spec(parts: WorkshopPart[]): WorkshopSpec {
  return { schema: "friday.workshop/v1", title: "t", units: "mm", parts };
}

describe("teardown, animation, selection, labels", () => {
  it("moves each top-level part away from the assembly centre, children with it", () => {
    const s = spec([
      part("left", { transform: { position: [-10, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] } }),
      part("right", { transform: { position: [10, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] } }),
      part("pin", { parent: "right", transform: { position: [0, 0, 2], rotation: [0, 0, 0], scale: [1, 1, 1] } }),
    ]);
    const decoded = decodeMesh(meshBody([tetra("left"), tetra("right"), tetra("pin")]));
    const assembly = buildAssembly(s, decoded.parts);
    const world = (id: string) => new THREE.Vector3().setFromMatrixPosition(assembly.parts.get(id)!.mesh!.matrixWorld);
    const before = { left: world("left"), right: world("right"), pin: world("pin") };
    applyExplode(assembly, 2);
    expect(world("left").x).toBeLessThan(before.left.x);
    expect(world("right").x).toBeGreaterThan(before.right.x);
    const shift = world("right").sub(before.right);
    expect(shift.length()).toBeCloseTo(2 * assembly.radius, 6);
    // The pin rides with its parent and separates from it upwards (its
    // centre sits right above the parent's): half the top-level amount.
    const own = world("pin").sub(before.pin).sub(shift);
    expect(own.distanceTo(new THREE.Vector3(0, 0, assembly.radius))).toBeLessThan(1e-6);
    applyExplode(assembly, 99); // clamped to 3x
    expect(world("right").sub(before.right).length()).toBeCloseTo(3 * assembly.radius, 6);
    applyExplode(assembly, 0);
    expect(world("right").distanceTo(before.right)).toBeLessThan(1e-9);
  });

  it("tears down a single-root build: children leave their parent, in world space despite its rotation and scale", () => {
    const s = spec([
      part("plate", { transform: { position: [0, 0, 0], rotation: [90, 0, 30], scale: [2, 1, 3] } }),
      part("gear", { parent: "plate" }),
      part("hand", { parent: "gear", transform: { position: [3, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] } }),
    ]);
    const decoded = decodeMesh(meshBody([tetra("plate"), tetra("gear"), tetra("hand")]));
    const assembly = buildAssembly(s, decoded.parts);
    const world = (id: string) => new THREE.Vector3().setFromMatrixPosition(assembly.parts.get(id)!.mesh!.matrixWorld);
    const before = { plate: world("plate"), gear: world("gear"), hand: world("hand") };
    applyExplode(assembly, 1);
    // One root: it stays put.
    expect(world("plate").distanceTo(before.plate)).toBeLessThan(1e-9);
    // The concentric gear rises straight up (+Z world) by half a radius.
    expect(world("gear").sub(before.gear).distanceTo(new THREE.Vector3(0, 0, 0.5 * assembly.radius))).toBeLessThan(1e-6);
    // The off-centre hand moves away from the gear's centre, on top of the gear's own move.
    const handOwn = world("hand").sub(before.hand).sub(world("gear").sub(before.gear));
    const away = before.hand.clone().sub(before.gear).normalize().multiplyScalar(0.5 * assembly.radius);
    expect(handOwn.distanceTo(away)).toBeLessThan(1e-6);
  });

  it("spreads parts that sit at the centre instead of leaving them stacked", () => {
    const decoded = decodeMesh(meshBody([tetra("a"), tetra("b")]));
    const assembly = buildAssembly(spec([part("a"), part("b")]), decoded.parts);
    applyExplode(assembly, 1);
    const a = new THREE.Vector3().setFromMatrixPosition(assembly.parts.get("a")!.mesh!.matrixWorld);
    const b = new THREE.Vector3().setFromMatrixPosition(assembly.parts.get("b")!.mesh!.matrixWorld);
    expect(a.distanceTo(b)).toBeGreaterThan(0.5);
  });

  it("turns an animated part about its own origin, children with it, and returns to rest", () => {
    const s = spec([
      part("gear", {
        transform: { position: [5, 0, 0], rotation: [0, 0, 0], scale: [2, 1, 1] },
        animation: { kind: "rotate", axis: "z", rpm: 15 },
      }),
      part("hand", { parent: "gear", transform: { position: [1, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] } }),
    ]);
    const decoded = decodeMesh(meshBody([tetra("gear"), tetra("hand")]));
    const assembly = buildAssembly(s, decoded.parts);
    const origin = () => new THREE.Vector3().setFromMatrixPosition(assembly.parts.get("gear")!.mesh!.matrixWorld);
    const hand = () => new THREE.Vector3().setFromMatrixPosition(assembly.parts.get("hand")!.mesh!.matrixWorld);
    expect(hand().toArray().map((n) => +n.toFixed(6))).toEqual([7, 0, 0]);
    applyAnimation(assembly, 1); // 15 rpm -> a quarter turn per second
    expect(origin().distanceTo(new THREE.Vector3(5, 0, 0))).toBeLessThan(1e-9);
    expect(hand().distanceTo(new THREE.Vector3(5, 2, 0))).toBeLessThan(1e-6);
    applyAnimation(assembly, 0);
    expect(hand().distanceTo(new THREE.Vector3(7, 0, 0))).toBeLessThan(1e-9);
  });

  it("oscillates within its amplitude", () => {
    const s = spec([part("arm", { animation: { kind: "oscillate", axis: "x", amplitude_deg: 30, period_s: 4 } })]);
    const assembly = buildAssembly(s, decodeMesh(meshBody([tetra("arm")])).parts);
    applyAnimation(assembly, 1);
    expect(assembly.parts.get("arm")!.anim.rotation.x).toBeCloseTo((30 * Math.PI) / 180, 9);
  });

  it("uses palette materials only, dims the unselected parts and never glows", () => {
    const s = spec([part("a", { material: "brass" }), part("b", { material: "not-a-material" })]);
    const assembly = buildAssembly(s, decodeMesh(meshBody([tetra("a"), tetra("b", [3, 0, 0])])).parts);
    const a = assembly.parts.get("a")!.mesh!.material;
    const b = assembly.parts.get("b")!.mesh!.material;
    for (const material of [a, b]) {
      expect(material.emissive.getHex()).toBe(0);
      for (const c of [material.color.r, material.color.g, material.color.b]) {
        expect(c).toBeGreaterThanOrEqual(0);
        expect(c).toBeLessThanOrEqual(1);
      }
    }
    applySelection(assembly, "a");
    expect(a.opacity).toBe(1);
    expect(b.opacity).toBeLessThan(1);
    applySelection(assembly, null);
    expect(b.opacity).toBe(1);
  });

  it("gives a part the guard skipped no mesh but keeps its children placed", () => {
    const s = spec([
      part("lost", { transform: { position: [4, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] } }),
      part("kid", { parent: "lost" }),
    ]);
    const assembly = buildAssembly(s, decodeMesh(meshBody([tetra("kid")])).parts);
    expect(assembly.parts.get("lost")!.mesh).toBeNull();
    expect(new THREE.Vector3().setFromMatrixPosition(assembly.parts.get("kid")!.mesh!.matrixWorld).x).toBe(4);
  });

  it("places labels at their projected anchors and hides those behind the camera", () => {
    const s = spec([
      part("front", { label: { text: "Ön", anchor: "top" } }),
      part("behind", {
        label: { text: "Arka", anchor: "top" },
        transform: { position: [0, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] },
      }),
    ]);
    const decoded = decodeMesh(meshBody([tetra("front"), tetra("behind", [0, 500, 0])]));
    const assembly = buildAssembly(s, decoded.parts);
    expect(labelWorldPosition(assembly.parts.get("front")!)!.toArray()).toEqual([0, 0, 1]);
    const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 1000);
    camera.position.set(0, 100, 0);
    camera.up.set(0, 0, 1);
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld(true);
    const front = document.createElement("span");
    const behind = document.createElement("span");
    placeLabels(assembly, new Map([["front", front], ["behind", behind]]), camera, { width: 200, height: 100 });
    expect(front.style.visibility).toBe("visible");
    expect(front.style.transform).toMatch(/^translate\(100\.0px, [0-9.]+px\)/);
    expect(behind.style.visibility).toBe("hidden");
    expect(front.textContent).toBe("");
  });

  it("fits the camera to the assembly's bounds, Z up", () => {
    const assembly = buildAssembly(spec([part("a")]), decodeMesh(meshBody([tetra("a", [0, 0, 0], 50)])).parts);
    const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 10);
    const target = new THREE.Vector3();
    const controls = { target, minDistance: 0, maxDistance: 0, update: () => undefined };
    fitCamera(camera, assembly, controls);
    expect(camera.up.toArray()).toEqual([0, 0, 1]);
    expect(target.distanceTo(assembly.center)).toBe(0);
    expect(camera.position.distanceTo(assembly.center)).toBeGreaterThan(assembly.radius * 2);
    expect(camera.far).toBeGreaterThan(camera.position.distanceTo(assembly.center));
  });
});

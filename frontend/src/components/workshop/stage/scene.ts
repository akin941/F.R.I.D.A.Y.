/**
 * The Workshop stage's scene graph (Phase 7 brief D11, D12). Built only
 * from a validated spec (ids, parents, transforms, materials, animations)
 * and the guarded, decoded meshes (`lib/workshop/mesh.ts`): numbers and
 * closed names, nothing executed and nothing parsed as markup.
 *
 * Per part, from the outside in:
 *
 *   explode   the teardown offset (identity at rest)
 *     └ node    position + rotation (Euler XYZ, degrees -> radians)
 *        └ anim    the part's own animation (identity at rest)
 *           └ scaled   scale
 *              ├ mesh       the part's local-space geometry
 *              └ children   (each with its own `explode` group)
 *
 * At rest `node · anim · scaled` is `T · Rx·Ry·Rz · S`, exactly the
 * backend's `local_matrix` (three's `Object3D.matrix` with Euler order
 * `XYZ`), composed down the parent chain -- the golden fixtures assert
 * it (`scene.test.ts`). The animation sits between R and S so a turning
 * part turns about its own origin without being sheared by its scale.
 * The assembly is Z-up in millimetres, as the server tessellates it.
 *
 * This module (with `StageGL.tsx`) is the Workshop's only three.js user;
 * it is reached through the stage's dynamic import alone (hud-scan.test.ts).
 */

import * as THREE from "three";
import type { DecodedPart } from "@/lib/workshop/mesh";
import { paletteEntry } from "@/lib/workshop/palette";
import type { Vec3, WorkshopAnimation, WorkshopSpec } from "@/lib/workshop/types";

const DEG = Math.PI / 180;

export interface PartNodes {
  id: string;
  node: THREE.Object3D;
  anim: THREE.Object3D;
  scaled: THREE.Object3D;
  mesh: THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial> | null;
  labelAnchor: Vec3 | null;
  animation: WorkshopAnimation | null;
  baseOpacity: number;
}

export interface Assembly {
  root: THREE.Group;
  parts: Map<string, PartNodes>;
  /**
   * Teardown groups: `perUnit` is the group's local offset for one unit
   * (mm) of world movement along its direction; `weight` scales the amount.
   */
  explode: { group: THREE.Group; perUnit: THREE.Vector3; weight: number }[];
  /** World bounds at rest (factor 0, no animation). */
  center: THREE.Vector3;
  radius: number;
  animated: boolean;
}

function finite(values: readonly number[], fallback: number): number[] {
  return values.map((value) => (Number.isFinite(value) ? value : fallback));
}

/** A part's world centre at rest: its mesh's bounds, else its origin. */
function partCenter(part: PartNodes): THREE.Vector3 {
  if (part.mesh) {
    const box = new THREE.Box3().setFromObject(part.mesh);
    if (!box.isEmpty()) return box.getCenter(new THREE.Vector3());
  }
  return new THREE.Vector3().setFromMatrixPosition(part.scaled.matrixWorld);
}

function geometryFor(part: DecodedPart): THREE.BufferGeometry {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(part.positions, 3));
  geometry.setIndex(new THREE.BufferAttribute(part.indices, 1));
  // Hard edges have their own vertices (server, D11): smooth normals here
  // give smooth curved walls and sharp edges.
  geometry.computeVertexNormals();
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  return geometry;
}

function materialFor(name: string): THREE.MeshStandardMaterial {
  const entry = paletteEntry(name);
  return new THREE.MeshStandardMaterial({
    color: new THREE.Color(entry.color[0], entry.color[1], entry.color[2]),
    metalness: entry.metalness,
    roughness: entry.roughness,
    transparent: entry.opacity < 1,
    opacity: entry.opacity,
    // The palette is the only colour source; nothing glows (no overbright).
    emissive: new THREE.Color(0, 0, 0),
    emissiveIntensity: 0,
    side: THREE.FrontSide,
  });
}

/** Build the scene graph of one version. Parts the guard skipped get no mesh. */
export function buildAssembly(spec: WorkshopSpec, meshes: DecodedPart[]): Assembly {
  const root = new THREE.Group();
  root.name = "workshop-assembly";
  const byId = new Map(meshes.map((mesh) => [mesh.id, mesh]));
  const parts = new Map<string, PartNodes>();

  for (const part of spec.parts) {
    const node = new THREE.Object3D();
    const anim = new THREE.Object3D();
    const scaled = new THREE.Object3D();
    const [px, py, pz] = finite(part.transform.position, 0);
    const [rx, ry, rz] = finite(part.transform.rotation, 0);
    const [sx, sy, sz] = finite(part.transform.scale, 1);
    node.position.set(px!, py!, pz!);
    node.rotation.set(rx! * DEG, ry! * DEG, rz! * DEG, "XYZ");
    scaled.scale.set(sx!, sy!, sz!);
    node.add(anim);
    anim.add(scaled);
    const decoded = byId.get(part.id);
    let mesh: PartNodes["mesh"] = null;
    if (decoded) {
      mesh = new THREE.Mesh(geometryFor(decoded), materialFor(part.material));
      mesh.name = part.id;
      scaled.add(mesh);
    }
    parts.set(part.id, {
      id: part.id,
      node,
      anim,
      scaled,
      mesh,
      labelAnchor: decoded?.labelAnchor ?? null,
      animation: part.animation,
      baseOpacity: paletteEntry(part.material).opacity,
    });
  }

  // Every part's node hangs under its own teardown group, in its parent's
  // `scaled` frame (or the assembly root's).
  const groups = new Map<string, THREE.Group>();
  const roots: string[] = [];
  for (const part of spec.parts) {
    const group = new THREE.Group();
    group.add(parts.get(part.id)!.node);
    groups.set(part.id, group);
  }
  for (const part of spec.parts) {
    const parent = part.parent ? parts.get(part.parent) : undefined;
    if (parent) parent.scaled.add(groups.get(part.id)!);
    else {
      root.add(groups.get(part.id)!);
      roots.push(part.id);
    }
  }
  root.updateMatrixWorld(true);

  const bounds = new THREE.Box3().setFromObject(root);
  const center = new THREE.Vector3();
  let radius = 1;
  if (!bounds.isEmpty()) {
    bounds.getCenter(center);
    radius = Math.max(bounds.getSize(new THREE.Vector3()).length() / 2, 1e-3);
  }

  const explode: Assembly["explode"] = [];
  // Top-level parts (brief D12): away from the assembly's centre, each with
  // its subtree; parts sitting at the centre are spread on a circle.
  if (roots.length > 1) {
    roots.forEach((id, index) => {
      const box = new THREE.Box3().setFromObject(groups.get(id)!);
      const direction = new THREE.Vector3();
      if (!box.isEmpty()) box.getCenter(direction).sub(center);
      if (direction.lengthSq() < 1e-12 * radius * radius) {
        const angle = (index / roots.length) * Math.PI * 2;
        direction.set(Math.cos(angle), Math.sin(angle), 0);
      }
      explode.push({ group: groups.get(id)!, perUnit: direction.normalize(), weight: 1 });
    });
  }
  // Nested parts: most builds hang everything under one base part, so each
  // child also separates from its parent -- along the offset between their
  // centres, or straight up (+Z, a stacked teardown) when they share one.
  // The world direction is converted into the parent's own frame, so the
  // group's local offset moves the part exactly that way in world space.
  for (const part of spec.parts) {
    const parent = part.parent ? parts.get(part.parent) : undefined;
    if (!parent) continue;
    const own = partCenter(parts.get(part.id)!);
    const direction = own.clone().sub(partCenter(parent));
    if (direction.lengthSq() < 1e-12 * radius * radius) direction.set(0, 0, 1);
    direction.normalize();
    const perUnit = parent.scaled
      .worldToLocal(own.clone().add(direction))
      .sub(parent.scaled.worldToLocal(own.clone()));
    explode.push({ group: groups.get(part.id)!, perUnit, weight: 0.5 });
  }

  return {
    root,
    parts,
    explode,
    center,
    radius,
    animated: spec.parts.some((part) => part.animation !== null),
  };
}

/**
 * Teardown (0..3): each top-level part moves `factor` assembly radii away
 * from the centre; each nested part a further half of that from its parent.
 */
export function applyExplode(assembly: Assembly, factor: number) {
  const amount = Math.min(3, Math.max(0, Number.isFinite(factor) ? factor : 0)) * assembly.radius;
  for (const { group, perUnit, weight } of assembly.explode) {
    group.position.copy(perUnit).multiplyScalar(amount * weight);
  }
  assembly.root.updateMatrixWorld(true);
}

/** The animation pose at `seconds` (0 = rest). */
export function applyAnimation(assembly: Assembly, seconds: number) {
  for (const part of assembly.parts.values()) {
    part.anim.rotation.set(0, 0, 0);
    const animation = part.animation;
    if (!animation || seconds === 0) continue;
    let angle = 0;
    if (animation.kind === "rotate") {
      angle = ((2 * Math.PI * animation.rpm) / 60) * seconds;
    } else {
      angle = animation.amplitude_deg * DEG * Math.sin((2 * Math.PI * seconds) / animation.period_s);
    }
    if (!Number.isFinite(angle)) continue;
    part.anim.rotation[animation.axis] = angle % (2 * Math.PI);
  }
  assembly.root.updateMatrixWorld(true);
}

/** Dim every part but the selected one (palette colours only; no emissive). */
export function applySelection(assembly: Assembly, selected: string | null) {
  for (const part of assembly.parts.values()) {
    const material = part.mesh?.material;
    if (!material) continue;
    const dimmed = selected !== null && part.id !== selected;
    material.opacity = dimmed ? Math.min(part.baseOpacity, 0.25) : part.baseOpacity;
    material.transparent = material.opacity < 1;
    material.depthWrite = !dimmed;
    material.needsUpdate = true;
  }
}

/** A label anchor (local vertex) in world space, or null. */
export function labelWorldPosition(part: PartNodes, target = new THREE.Vector3()): THREE.Vector3 | null {
  if (!part.labelAnchor || !part.mesh) return null;
  return target.set(...part.labelAnchor).applyMatrix4(part.mesh.matrixWorld);
}

/** Minimal shape of the orbit controls the fit touches (keeps this module testable). */
export interface FitControls {
  target: THREE.Vector3;
  minDistance: number;
  maxDistance: number;
  update: () => unknown;
}

/** Fit a Z-up perspective camera (and its orbit target) to the assembly's bounds. */
export function fitCamera(camera: THREE.PerspectiveCamera, assembly: Assembly, controls: FitControls | null) {
  const radius = Math.max(assembly.radius, 1);
  const halfFov = ((camera.fov || 40) * Math.PI) / 360;
  const distance = (radius / Math.sin(halfFov)) * 1.3;
  const direction = new THREE.Vector3(1, -1.4, 0.9).normalize();
  camera.up.set(0, 0, 1);
  camera.position.copy(assembly.center).addScaledVector(direction, distance);
  camera.near = Math.max(distance / 1000, 0.01);
  camera.far = distance * 20 + radius * 10;
  camera.updateProjectionMatrix();
  if (controls) {
    controls.target.copy(assembly.center);
    controls.minDistance = radius * 0.2;
    controls.maxDistance = distance * 8;
    controls.update();
  } else {
    camera.lookAt(assembly.center);
  }
}

/**
 * Move each label element to its anchor's screen position (CSS pixels),
 * hidden when the anchor is behind the camera or off screen. Only the
 * element's `style.visibility` and `style.transform` are written -- never
 * its content.
 */
export function placeLabels(
  assembly: Assembly,
  elements: ReadonlyMap<string, HTMLElement>,
  camera: THREE.Camera,
  size: { width: number; height: number },
  scratch = new THREE.Vector3(),
) {
  for (const [id, element] of elements) {
    const part = assembly.parts.get(id);
    const world = part ? labelWorldPosition(part, scratch) : null;
    if (world) world.project(camera);
    const visible =
      world !== null && world.z > -1 && world.z < 1 && Math.abs(world.x) <= 1.05 && Math.abs(world.y) <= 1.05;
    if (!world || !visible) {
      element.style.visibility = "hidden";
      continue;
    }
    const x = ((world.x + 1) / 2) * size.width;
    const y = ((1 - world.y) / 2) * size.height;
    element.style.visibility = "visible";
    element.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -120%)`;
  }
}

export function disposeAssembly(assembly: Assembly) {
  for (const part of assembly.parts.values()) {
    part.mesh?.geometry.dispose();
    part.mesh?.material.dispose();
  }
}

"use client";

/**
 * The Workshop stage (Phase 7 brief D12): React Three Fiber over the
 * guarded meshes. Pixel ratio capped at 2, `frameloop="demand"` unless an
 * animation is playing, orbit controls from three's examples wired here
 * (no drei), the camera fitted to the version's bounds, ACES filmic tone
 * mapping with a fixed exposure and constant light intensities, palette
 * materials only. A lost WebGL context is reported to the page, which
 * offers a retry. Loaded only through `WorkshopStage`'s dynamic import.
 */

import { useCallback, useEffect, useMemo, useRef } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { LabelOverlay, type StageLabel } from "@/components/workshop/stage/LabelOverlay";
import {
  applyAnimation,
  applyExplode,
  applySelection,
  buildAssembly,
  disposeAssembly,
  fitCamera,
  placeLabels,
  type Assembly,
} from "@/components/workshop/stage/scene";
import { encodeCanvas } from "@/lib/workshop/encode-image";
import type { DecodedPart } from "@/lib/workshop/mesh";
import type { StageSnapshot, WorkshopSpec } from "@/lib/workshop/types";

/**
 * Phase 7b D11/D12 (ADR-027 decisions 6 and 7): the studio finish's
 * snapshot. Renders ONE frame at a fixed 1024 × 1024 with the labels hidden
 * (they are an HTML overlay, never canvas pixels, so model-written text is
 * never in the image; they are hidden anyway while the frame is taken) and
 * hands the WebGL canvas to the one allowed encoder, `encodeCanvas`, in the
 * same task as the render (no `preserveDrawingBuffer`): the encoder first
 * fills a 2D canvas with the solid `background` the style prompt names and
 * draws the stage over it, so the PNG has no transparency. The previous
 * size, pixel ratio, camera aspect and label visibility are restored before
 * this returns. The result is a request body only (`FormData`).
 */
export const SNAPSHOT_SIZE = 1024;

export interface SnapshotTarget {
  gl: Pick<THREE.WebGLRenderer, "getSize" | "getPixelRatio" | "setPixelRatio" | "setSize" | "render" | "domElement">;
  scene: THREE.Object3D;
  camera: THREE.Camera;
  labels: Iterable<HTMLElement>;
}

export function takeSnapshot({ gl, scene, camera, labels }: SnapshotTarget, background: string): Promise<Blob> {
  const hidden = [...labels].map((element) => [element, element.style.visibility] as const);
  const size = gl.getSize(new THREE.Vector2());
  const ratio = gl.getPixelRatio();
  const perspective = camera instanceof THREE.PerspectiveCamera ? camera : null;
  const aspect = perspective?.aspect ?? 1;
  try {
    for (const [element] of hidden) element.style.visibility = "hidden";
    gl.setPixelRatio(1);
    gl.setSize(SNAPSHOT_SIZE, SNAPSHOT_SIZE, false);
    if (perspective) {
      perspective.aspect = 1;
      perspective.updateProjectionMatrix();
    }
    gl.render(scene, camera);
    // Same task as the render: the drawing buffer is still intact here, and
    // `encodeCanvas` composites it onto the background synchronously.
    return encodeCanvas(gl.domElement, { type: "image/png", background });
  } catch (error) {
    return Promise.reject(error);
  } finally {
    if (perspective) {
      perspective.aspect = aspect;
      perspective.updateProjectionMatrix();
    }
    gl.setPixelRatio(ratio);
    gl.setSize(size.x, size.y, false);
    for (const [element, visibility] of hidden) element.style.visibility = visibility;
  }
}

export interface StageGLProps {
  spec: WorkshopSpec;
  parts: DecodedPart[];
  labels: StageLabel[];
  selected: string | null;
  explode: number;
  playing: boolean;
  showLabels: boolean;
  /** Changing it re-fits the camera. */
  resetToken: number;
  onContextLost: () => void;
  /** The accessible name of the focusable stage (arrow keys pan the view). */
  label: string;
  /** Phase 7b D12: filled with the stage's `snapshot()` while it is mounted. */
  snapshotRef?: React.RefObject<StageSnapshot | null>;
  /**
   * Called with `true` once the snapshot is registered and `false` when this
   * scene removes it: the Canvas mounts its scene asynchronously (lazy
   * module, measured size), so a request must wait for it.
   */
  onSnapshotReady?: (ready: boolean) => void;
}

/** Fixed lighting and exposure: nothing about them comes from a spec. */
const EXPOSURE = 1;

export default function StageGL(props: StageGLProps) {
  const labelElements = useRef(new Map<string, HTMLElement>());
  const register = useCallback((id: string, element: HTMLElement | null) => {
    if (element) labelElements.current.set(id, element);
    else labelElements.current.delete(id);
  }, []);
  const { onContextLost } = props;
  const hostRef = useRef<HTMLDivElement>(null);

  return (
    <div
      ref={hostRef}
      role="group"
      aria-label={props.label}
      tabIndex={0}
      className="relative size-full rounded-md outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
      data-testid="workshop-stage-gl"
    >
      <Canvas
        frameloop={props.playing ? "always" : "demand"}
        dpr={[1, 2]}
        camera={{ fov: 40, near: 0.1, far: 100_000, up: [0, 0, 1], position: [200, -280, 180] }}
        gl={{ antialias: true, alpha: true, powerPreference: "default" }}
        onCreated={({ gl }) => {
          gl.toneMapping = THREE.ACESFilmicToneMapping;
          gl.toneMappingExposure = EXPOSURE;
          gl.outputColorSpace = THREE.SRGBColorSpace;
          gl.domElement.addEventListener("webglcontextlost", (event) => {
            event.preventDefault();
            onContextLost();
          });
        }}
      >
        <ambientLight intensity={0.55} />
        <hemisphereLight args={[0xffffff, 0x404048, 0.6]} />
        <directionalLight position={[1, -1.5, 2]} intensity={1.4} />
        <directionalLight position={[-1.5, 1, 0.5]} intensity={0.45} />
        <SceneContent {...props} labelElements={labelElements} hostRef={hostRef} />
      </Canvas>
      <LabelOverlay
        labels={props.showLabels ? props.labels : []}
        register={register}
        selected={props.selected}
      />
    </div>
  );
}

function SceneContent({
  spec,
  parts,
  selected,
  explode,
  playing,
  showLabels,
  resetToken,
  labelElements,
  hostRef,
  snapshotRef,
  onSnapshotReady,
}: StageGLProps & {
  labelElements: React.RefObject<Map<string, HTMLElement>>;
  hostRef: React.RefObject<HTMLDivElement | null>;
}) {
  const assembly = useMemo(() => buildAssembly(spec, parts), [spec, parts]);
  const invalidate = useThree((state) => state.invalidate);
  const getState = useThree((state) => state.get);
  const clock = useRef(0);

  // Phase 7b D12: the snapshot the finish panel asks for (one frame, labels
  // hidden, then the normal view is drawn again).
  useEffect(() => {
    if (!snapshotRef) return;
    const snapshot: StageSnapshot = async (background: string) => {
      const { gl, scene, camera } = getState();
      try {
        return await takeSnapshot({ gl, scene, camera, labels: labelElements.current.values() }, background);
      } finally {
        invalidate();
      }
    };
    snapshotRef.current = snapshot;
    onSnapshotReady?.(true);
    return () => {
      // Only our own: the Canvas reconciler may unmount a replaced scene
      // AFTER the new scene registered its snapshot (another build opened).
      if (snapshotRef.current === snapshot) {
        snapshotRef.current = null;
        onSnapshotReady?.(false);
      }
    };
  }, [snapshotRef, onSnapshotReady, getState, invalidate, labelElements]);

  useEffect(() => () => disposeAssembly(assembly), [assembly]);

  useEffect(() => {
    applyExplode(assembly, explode);
    invalidate();
  }, [assembly, explode, invalidate]);

  useEffect(() => {
    applySelection(assembly, selected);
    invalidate();
  }, [assembly, selected, invalidate]);

  useEffect(() => {
    if (!playing) {
      clock.current = 0;
      applyAnimation(assembly, 0);
      invalidate();
    }
  }, [assembly, playing, invalidate]);

  useEffect(() => {
    invalidate();
  }, [showLabels, invalidate]);

  const scratch = useRef(new THREE.Vector3());
  useFrame((state, delta) => {
    if (playing && assembly.animated) {
      clock.current += Math.min(delta, 0.1);
      applyAnimation(assembly, clock.current);
    }
    placeLabels(assembly, labelElements.current, state.camera, state.size, scratch.current);
  });

  return (
    <>
      <primitive object={assembly.root} />
      <Controls assembly={assembly} resetToken={resetToken} hostRef={hostRef} />
    </>
  );
}

function Controls({
  assembly,
  resetToken,
  hostRef,
}: {
  assembly: Assembly;
  resetToken: number;
  hostRef: React.RefObject<HTMLDivElement | null>;
}) {
  const get = useThree((state) => state.get);
  const invalidate = useThree((state) => state.invalidate);
  const controlsRef = useRef<OrbitControls | null>(null);

  useEffect(() => {
    const { camera, gl } = get();
    const controls = new OrbitControls(camera, gl.domElement);
    controls.enableDamping = false;
    controls.screenSpacePanning = true;
    // Arrow keys pan while the stage (the focusable wrapper) has focus.
    controls.listenToKeyEvents(hostRef.current ?? gl.domElement);
    const onChange = () => invalidate();
    controls.addEventListener("change", onChange);
    controlsRef.current = controls;
    return () => {
      controls.removeEventListener("change", onChange);
      controls.stopListenToKeyEvents();
      controls.dispose();
      controlsRef.current = null;
    };
  }, [get, invalidate, hostRef]);

  useEffect(() => {
    fitCamera(get().camera as THREE.PerspectiveCamera, assembly, controlsRef.current);
    invalidate();
  }, [assembly, resetToken, get, invalidate]);

  return null;
}

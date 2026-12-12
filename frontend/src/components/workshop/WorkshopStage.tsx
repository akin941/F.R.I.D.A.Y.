"use client";

import { Component, useId, useMemo, useState, useSyncExternalStore, type ReactNode, type RefObject } from "react";
import dynamic from "next/dynamic";
import { Pause, Play, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { StageLabel } from "@/components/workshop/stage/LabelOverlay";
import { tr } from "@/lib/i18n/tr";
import type { DecodedMesh } from "@/lib/workshop/mesh";
import type { StageSnapshot, WorkshopSpec } from "@/lib/workshop/types";

/**
 * The stage's frame (Phase 7 brief D12): the toolbar (teardown toggle and
 * distance, motion, labels, reset view) and the WebGL view, which is
 * reached ONLY through this dynamic `import()` so three.js stays out of
 * every route's entry chunks (hud-scan.test.ts, check-hud-bundle.mjs).
 * Without WebGL, or when the GL module fails, the part list is the text
 * alternative; a lost context offers a retry.
 */
const StageGL = dynamic(() => import("@/components/workshop/stage/StageGL"), {
  ssr: false,
  loading: () => null,
});

const copy = tr.workshop.stage;

function detectWebgl(): boolean {
  if (typeof document === "undefined") return false;
  try {
    const canvas = document.createElement("canvas");
    return Boolean(canvas.getContext("webgl2") ?? canvas.getContext("webgl"));
  } catch {
    return false;
  }
}

const REDUCED = "(prefers-reduced-motion: reduce)";

function subscribeReduced(onChange: () => void) {
  if (typeof window === "undefined" || !window.matchMedia) return () => undefined;
  const query = window.matchMedia(REDUCED);
  query.addEventListener?.("change", onChange);
  return () => query.removeEventListener?.("change", onChange);
}

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && Boolean(window.matchMedia?.(REDUCED).matches);
}

class StageBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export interface WorkshopStageProps {
  spec: WorkshopSpec;
  mesh: DecodedMesh;
  selected: string | null;
  /** Test seam: WebGL detection. */
  webglAvailable?: () => boolean;
  /** Phase 7b D12: the stage fills it with its `snapshot()` (the studio finish). */
  snapshotRef?: RefObject<StageSnapshot | null>;
  /** `true` once the rendered scene registered its snapshot (see StageGL). */
  onSnapshotReady?: (ready: boolean) => void;
}

export function WorkshopStage({
  spec,
  mesh,
  selected,
  webglAvailable = detectWebgl,
  snapshotRef,
  onSnapshotReady,
}: WorkshopStageProps) {
  const reduced = useSyncExternalStore(subscribeReduced, prefersReducedMotion, () => true);
  const [webgl] = useState(webglAvailable);
  const [explodeOn, setExplodeOn] = useState(false);
  const [explode, setExplode] = useState(1);
  // `null` until the owner chooses: follows prefers-reduced-motion (paused).
  const [playChoice, setPlayChoice] = useState<boolean | null>(null);
  const [showLabels, setShowLabels] = useState(true);
  const [resetToken, setResetToken] = useState(0);
  const [lost, setLost] = useState(false);
  const [generation, setGeneration] = useState(0);
  const sliderId = useId();
  const hintId = useId();

  const animated = spec.parts.some((part) => part.animation !== null);
  const playing = animated && (playChoice ?? !reduced);
  const labels: StageLabel[] = useMemo(
    () =>
      spec.parts.flatMap((part) =>
        part.label && mesh.parts.some((p) => p.id === part.id && p.labelAnchor)
          ? [{ id: part.id, text: part.label.text }]
          : [],
      ),
    [spec, mesh],
  );

  const fallback = (
    <div className="flex size-full items-center justify-center p-6 text-center text-sm text-muted-foreground">
      {copy.noWebgl}
    </div>
  );

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            className="size-4 accent-primary"
            checked={explodeOn}
            onChange={(event) => setExplodeOn(event.target.checked)}
          />
          {copy.teardown}
        </label>
        <div className="flex items-center gap-2">
          <label htmlFor={sliderId} className={explodeOn ? undefined : "text-muted-foreground"}>
            {copy.explode}
          </label>
          <input
            id={sliderId}
            type="range"
            min={0}
            max={3}
            step={0.1}
            value={explode}
            disabled={!explodeOn}
            onChange={(event) => setExplode(Number(event.target.value))}
            aria-valuetext={`${explode.toFixed(1)}×`}
            className="w-32 accent-primary"
          />
          <span aria-hidden className="w-8 text-xs text-muted-foreground tabular-nums">
            {explode.toFixed(1)}×
          </span>
        </div>
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            className="size-4 accent-primary"
            checked={showLabels}
            onChange={(event) => setShowLabels(event.target.checked)}
          />
          {copy.showLabels}
        </label>
        {animated ? (
          <Button
            variant="outline"
            size="sm"
            aria-pressed={playing}
            onClick={() => setPlayChoice(!playing)}
          >
            {playing ? <Pause aria-hidden /> : <Play aria-hidden />}
            {playing ? copy.pause : copy.play}
          </Button>
        ) : null}
        <Button variant="outline" size="sm" onClick={() => setResetToken((n) => n + 1)}>
          <RotateCcw aria-hidden />
          {copy.resetView}
        </Button>
      </div>

      <div className="relative aspect-[4/3] w-full overflow-hidden rounded-lg border bg-muted/40 sm:aspect-[16/10]">
        {!webgl ? (
          fallback
        ) : lost ? (
          <div className="flex size-full flex-col items-center justify-center gap-3 p-6 text-center text-sm">
            <p role="alert">{copy.contextLost}</p>
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setLost(false);
                setGeneration((n) => n + 1);
              }}
            >
              {copy.retry}
            </Button>
          </div>
        ) : (
          <StageBoundary key={generation} fallback={fallback}>
            <StageGL
              spec={spec}
              parts={mesh.parts}
              labels={labels}
              selected={selected}
              explode={explodeOn ? explode : 0}
              playing={playing}
              showLabels={showLabels}
              resetToken={resetToken}
              onContextLost={() => setLost(true)}
              label={copy.label}
              snapshotRef={snapshotRef}
              onSnapshotReady={onSnapshotReady}
            />
          </StageBoundary>
        )}
      </div>
      <p id={hintId} className="text-xs text-muted-foreground">
        {copy.hint}
      </p>
    </div>
  );
}

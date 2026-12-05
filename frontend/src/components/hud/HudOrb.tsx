"use client";

import { Component, useEffect, useState, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { HudCanvasOrb } from "@/components/hud/HudCanvasOrb";
import { HudCore } from "@/components/hud/HudCore";
import type { CoreActivity } from "@/lib/hud/core";
import type { HudState } from "@/lib/hud/states";

/**
 * Picks the HUD orb renderer (Phase 6 A8): the WebGL orb when WebGL is
 * available and motion is not reduced, the Canvas-2D orb otherwise -- and
 * whenever the GL module fails to load, throws, or loses its context.
 *
 * The GL module is reached ONLY through this dynamic `import()`, so the
 * three.js / R3F code lives in its own chunk that only /hud ever requests
 * (`hud-bundle.test.ts` guards the import graph).
 */
const HudOrbGL = dynamic(() => import("@/components/hud/orb/HudOrbGL"), {
  ssr: false,
  loading: () => null,
});

export interface HudOrbProps {
  state: HudState;
  fps: number;
  reducedMotion: boolean;
  level?: () => number;
  size?: number;
  /** Test seam: WebGL detection. */
  webglAvailable?: () => boolean;
  /**
   * Phase 11 D15: whose voice the state is -- the browser's, or the Mac
   * node's (`voice.state`) while the browser is idle.
   */
  source?: "browser" | "node";
  /**
   * Which emblem: Friday's animated core (Canvas 2D, all motion settings
   * honoured) or the classic orb (WebGL, Canvas-2D fallback).
   */
  variant?: "core" | "classic";
  /** The running work's kind, for the core's activity layer. */
  activity?: CoreActivity | null;
  /** The core's rotating text ring (the state label). */
  ringText?: string;
  /** The background is always dark (the full-screen HUD stage). */
  dark?: boolean;
}

export function detectWebGL(): boolean {
  if (typeof document === "undefined") return false;
  try {
    const canvas = document.createElement("canvas");
    return Boolean(canvas.getContext("webgl2") ?? canvas.getContext("webgl"));
  } catch {
    return false;
  }
}

class GLBoundary extends Component<{ fallback: ReactNode; onError: () => void; children: ReactNode }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch() {
    this.props.onError();
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export function HudOrb({
  state,
  fps,
  reducedMotion,
  level,
  size = 260,
  webglAvailable = detectWebGL,
  source = "browser",
  variant = "classic",
  activity = null,
  ringText = "",
  dark,
}: HudOrbProps) {
  // Detected after mount: the server render (and the first client render)
  // is always the canvas orb, so hydration never mismatches.
  const [gl, setGl] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    // The core never uses GL: no probe (it would create a throwaway context).
    if (variant === "core") return;
    /* eslint-disable-next-line react-hooks/set-state-in-effect -- one-time browser capability probe after mount */
    setGl(webglAvailable());
  }, [webglAvailable, variant]);
  if (variant === "core") {
    // The core is Canvas 2D: no GL probe, and reduced motion is its 0 fps
    // static frame (the caller's budget), not a different renderer.
    return (
      <div data-testid="hud-orb" data-renderer="core" data-state={state} data-source={source}>
        <HudCore state={state} fps={fps} level={level} size={size} activity={activity} ringText={ringText} />
      </div>
    );
  }
  const fallback = <HudCanvasOrb state={state} fps={fps} level={level} size={size} />;
  if (!gl || failed || reducedMotion) {
    return (
      <div data-testid="hud-orb" data-renderer="canvas" data-state={state} data-source={source}>
        {fallback}
      </div>
    );
  }
  return (
    <div data-testid="hud-orb" data-renderer="webgl" data-state={state} data-source={source}>
      <GLBoundary fallback={fallback} onError={() => setFailed(true)}>
        <HudOrbGL state={state} fps={fps} level={level} size={size} dark={dark} onFailure={() => setFailed(true)} />
      </GLBoundary>
    </div>
  );
}

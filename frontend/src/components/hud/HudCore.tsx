"use client";

import { useEffect, useRef } from "react";
import {
  CORE_MOTION,
  CORE_PALETTE,
  coreEnergy,
  tickShape,
  type CoreActivity,
} from "@/lib/hud/core";
import { FrameLoop, type FrameLoopDeps } from "@/lib/hud/frame-loop";
import type { HudState } from "@/lib/hud/states";

/**
 * Friday's core: the HUD's animated emblem (see `lib/hud/core.ts`). Canvas
 * 2D, dependency-free, driven by the same HUD frame budget as the orbs: at
 * 0 fps (hidden tab, reduced motion, battery rest) it holds no animation
 * frame and draws ONE static frame per change, which still shows the state
 * by colour and ring shape (and the text label beside it carries it too).
 *
 * Layers, outside in: a dark well with a thin bezel; a 72-tick ring that is
 * a radial equaliser while Friday listens or speaks; a six-segment ring
 * (chasing comet while thinking, amber sequence while waiting for an
 * approval, broken while disconnected); a dashed inner ring; ripples (in
 * while listening, out while speaking); the activity layer while work runs;
 * and the glowing hexagonal lens at the centre.
 */
export interface HudCoreProps {
  state: HudState;
  /** Frames per second allowed right now (0 = one static frame). */
  fps: number;
  level?: () => number;
  size?: number;
  /** What kind of work runs (shown only in *tool-running*). */
  activity?: CoreActivity | null;
  /** Test seam: replace requestAnimationFrame. */
  frameDeps?: FrameLoopDeps;
}

const TAU = Math.PI * 2;
const TICKS = 72;
const SEGMENTS = 6;

export function HudCore({ state, fps, level, size = 280, activity = null, frameDeps }: HudCoreProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  const fpsRef = useRef(fps);
  const levelRef = useRef(level);
  const activityRef = useRef(activity);
  const drawRef = useRef<((now: number) => void) | null>(null);
  const loopRef = useRef<FrameLoop | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d") ?? null;
    if (!canvas || !ctx) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = size * dpr;
    canvas.height = size * dpr;
    const start = performance.now();
    let smoothed = 0;
    // Phases accumulate so a speed change never makes a ring jump.
    let last = start;
    let tickAngle = 0;
    let segAngle = 0;

    const c = size / 2;
    const R = size * 0.48;
    // The well never changes: one gradient per size.
    const well = ctx.createRadialGradient(c, c, R * 0.1, c, c, R);
    well.addColorStop(0, "#0b1424");
    well.addColorStop(0.75, "#060b16");
    well.addColorStop(1, "#03060c");

    function stroke(color: string, width: number, alpha: number, glow = 0) {
      if (!ctx) return;
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.globalAlpha = alpha;
      ctx.shadowColor = color;
      ctx.shadowBlur = glow;
      ctx.stroke();
    }

    function circle(radius: number) {
      ctx?.beginPath();
      ctx?.arc(c, c, Math.max(radius, 0.1), 0, TAU);
    }

    function arc(radius: number, from: number, span: number) {
      ctx?.beginPath();
      ctx?.arc(c, c, Math.max(radius, 0.1), from, from + span);
    }

    function polar(radius: number, angle: number): [number, number] {
      return [c + Math.cos(angle) * radius, c + Math.sin(angle) * radius];
    }

    function draw(now: number) {
      if (!ctx) return;
      const current = stateRef.current;
      const motion = CORE_MOTION[current];
      const [core, glow] = CORE_PALETTE[current];
      const animated = fpsRef.current > 0;
      const t = animated ? (now - start) / 1000 : 0;
      const dt = animated ? Math.min(Math.max((now - last) / 1000, 0), 0.25) : 0;
      last = now;
      tickAngle += dt * motion.ticks;
      segAngle += dt * motion.segments;
      const raw = Math.max(0, Math.min(1, levelRef.current?.() ?? 0));
      smoothed = animated ? smoothed * 0.6 + raw * 0.4 : raw;
      const energy = coreEnergy(current, smoothed, t);
      const levelDriven = current === "speaking" || current === "listening";

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.globalCompositeOperation = "source-over";
      ctx.globalAlpha = 1;
      ctx.shadowBlur = 0;
      ctx.clearRect(0, 0, size, size);

      // The well: a dark lens so the glow reads the same in both themes.
      circle(R);
      ctx.fillStyle = well;
      ctx.fill();
      circle(R - 0.5);
      stroke("#ffffff", 1, 0.08);

      ctx.globalCompositeOperation = "lighter";

      // Halo behind everything.
      const halo = ctx.createRadialGradient(c, c, R * 0.15, c, c, R * 0.95);
      halo.addColorStop(0, core);
      halo.addColorStop(1, `${core}00`);
      circle(R * 0.95);
      ctx.globalAlpha = 0.1 + 0.18 * energy;
      ctx.fillStyle = halo;
      ctx.fill();

      // Outer tick ring / radial equaliser.
      for (let i = 0; i < TICKS; i += 1) {
        const a = tickAngle + (i / TICKS) * TAU;
        const major = i % 6 === 0;
        const base = major ? R * 0.06 : R * 0.03;
        const extra = levelDriven ? tickShape(i, TICKS, t, energy) * R * (current === "speaking" ? 0.13 : 0.08) : 0;
        const inner = R * 0.82;
        const [x1, y1] = polar(inner, a);
        const [x2, y2] = polar(inner + base + extra, a);
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        const lit = levelDriven ? 0.35 + 0.65 * (extra / (R * 0.13)) : 0;
        stroke(
          major || lit > 0.6 ? glow : core,
          major ? 1.6 : 1.2,
          Math.min(1, (major ? 0.75 : 0.45) * (0.6 + 0.4 * energy) + lit * 0.4),
        );
      }

      // Bracket arcs on the rim, turning against each other.
      for (let k = 0; k < 2; k += 1) {
        const dir = k === 0 ? 1 : -1;
        const from = tickAngle * 3 * dir + k * Math.PI;
        arc(R * 0.95, from, Math.PI * 0.55);
        stroke(glow, 1.2, 0.35 + 0.3 * energy, 6);
        const [x, y] = polar(R * 0.95, from + Math.PI * 0.55);
        ctx.beginPath();
        ctx.arc(x, y, 1.8, 0, TAU);
        ctx.fillStyle = glow;
        ctx.globalAlpha = 0.9;
        ctx.fill();
      }

      // Six-segment ring.
      const segRadius = R * 0.7;
      const span = TAU / SEGMENTS;
      for (let i = 0; i < SEGMENTS; i += 1) {
        let alpha = 0.55 + 0.35 * energy;
        let gap = motion.gap;
        if (current === "awaiting-approval" && animated) {
          // One segment lit at a time, travelling round: "your turn".
          const lit = Math.floor(t * 4) % SEGMENTS;
          alpha = i === lit ? 1 : 0.3;
        } else if ((current === "error" || current === "disconnected") && animated) {
          alpha *= 0.55 + 0.45 * Math.abs(Math.sin(t * 7 + i * 1.7));
          gap += 0.08 * Math.sin(t * 3 + i);
        }
        const from = segAngle + i * span + (span * gap) / 2;
        arc(segRadius, from, span * (1 - gap));
        stroke(core, R * 0.035, alpha, 10);
      }

      // Thinking: a comet chases round the segment ring.
      if (current === "thinking") {
        const head = t * 3.2;
        for (let k = 1; k < 5; k += 1) {
          arc(segRadius, head - k * 0.2, 0.2);
          stroke(glow, R * 0.05, (1 - k / 5) * 0.55);
        }
        arc(segRadius, head - 0.2, 0.2);
        stroke(glow, R * 0.05, 0.95, 12);
      }

      // Dashed inner ring, turning against the segments.
      const dashRadius = R * 0.56;
      for (let i = 0; i < 36; i += 1) {
        arc(dashRadius, -segAngle * 1.6 + (i / 36) * TAU, (TAU / 36) * 0.45);
        stroke(core, 1.2, 0.35 + 0.25 * energy);
      }

      // Ripples: in while listening, out while speaking.
      if (animated && levelDriven) {
        for (let k = 0; k < 3; k += 1) {
          const phase = (t * (current === "speaking" ? 0.9 : 0.6) + k / 3) % 1;
          const r =
            current === "speaking" ? R * (0.3 + phase * 0.5) : R * (0.8 - phase * 0.5);
          const fade = current === "speaking" ? 1 - phase : phase;
          circle(r);
          stroke(glow, 1.5, fade * (0.15 + 0.5 * energy), 8);
        }
      }

      // The activity layer: what kind of work is running.
      if (current === "tool-running") drawActivity(activityRef.current ?? "generic", t, glow, core);

      // The lens: a hexagon in a bright core.
      const coreRadius = R * (0.2 + (current === "speaking" ? 0.14 : 0.08) * energy);
      const lens = ctx.createRadialGradient(c, c, 0, c, c, coreRadius * 1.6);
      lens.addColorStop(0, "#ffffff");
      lens.addColorStop(0.35, glow);
      lens.addColorStop(0.7, core);
      lens.addColorStop(1, `${core}00`);
      circle(coreRadius * 1.6);
      ctx.globalAlpha = 0.5 + 0.5 * energy;
      ctx.shadowBlur = 0;
      ctx.fillStyle = lens;
      ctx.fill();

      const hexRadius = R * 0.3;
      ctx.beginPath();
      for (let i = 0; i < 6; i += 1) {
        const [x, y] = polar(hexRadius, tickAngle * -2 + (i / 6) * TAU + Math.PI / 6);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.closePath();
      stroke(glow, 1.4, 0.55 + 0.4 * energy, 10);
      circle(R * 0.38);
      stroke(core, 1, 0.3);

      ctx.globalCompositeOperation = "source-over";
      ctx.globalAlpha = 1;
      ctx.shadowBlur = 0;
    }

    function drawActivity(kind: CoreActivity, t: number, glow: string, core: string) {
      if (!ctx) return;
      const r = R * 0.63;
      switch (kind) {
        case "terminal": {
          // A command sweep: a radar wedge with blips left behind.
          const sweep = t * 2.4;
          for (let k = 0; k < 18; k += 1) {
            ctx.beginPath();
            ctx.moveTo(c, c);
            ctx.arc(c, c, r, sweep - (k + 1) * 0.04, sweep - k * 0.04);
            ctx.closePath();
            ctx.fillStyle = glow;
            ctx.globalAlpha = (1 - k / 18) * 0.22;
            ctx.shadowBlur = 0;
            ctx.fill();
          }
          for (let k = 0; k < 6; k += 1) {
            const a = k * 1.9 + 0.4;
            const behind = (((sweep - a) % TAU) + TAU) % TAU;
            const [x, y] = polar(r * (0.45 + 0.08 * k), a);
            ctx.beginPath();
            ctx.arc(x, y, 2.2, 0, TAU);
            ctx.fillStyle = glow;
            ctx.globalAlpha = Math.max(0, 1 - behind / 2.5);
            ctx.shadowColor = glow;
            ctx.shadowBlur = 8;
            ctx.fill();
          }
          break;
        }
        case "read": {
          // Data streaming in along the spokes.
          for (let k = 0; k < 12; k += 1) {
            const a = (k / 12) * TAU + 0.13;
            const p = (t * 0.8 + k * 0.37) % 1;
            const [x1, y1] = polar(r * (1 - p * 0.6), a);
            const [x2, y2] = polar(r * (1 - p * 0.6) - R * 0.06, a);
            ctx.beginPath();
            ctx.moveTo(x1, y1);
            ctx.lineTo(x2, y2);
            stroke(glow, 2, 0.25 + 0.6 * p, 8);
          }
          break;
        }
        case "control": {
          // Target brackets locking on and releasing.
          const lock = 0.5 + 0.5 * Math.sin(t * 3);
          const br = r * (0.8 + 0.2 * lock);
          const turn = t * 0.6;
          for (let k = 0; k < 4; k += 1) {
            const a = turn + k * (Math.PI / 2) + Math.PI / 4;
            arc(br, a - 0.25, 0.5);
            stroke(glow, 2.4, 0.5 + 0.5 * lock, 10);
          }
          ctx.beginPath();
          const [hx1, hy1] = polar(br * 0.3, turn);
          const [hx2, hy2] = polar(br * 0.3, turn + Math.PI);
          ctx.moveTo(hx1, hy1);
          ctx.lineTo(hx2, hy2);
          stroke(core, 1, 0.4 * lock);
          break;
        }
        case "generic": {
          // Two satellites orbiting, each with a short trail.
          for (let s = 0; s < 2; s += 1) {
            const head = t * 2 + s * Math.PI;
            arc(r, head - 0.6, 0.6);
            stroke(core, 1.5, 0.4, 6);
            const [x, y] = polar(r, head);
            ctx.beginPath();
            ctx.arc(x, y, 3, 0, TAU);
            ctx.fillStyle = glow;
            ctx.globalAlpha = 0.95;
            ctx.shadowColor = glow;
            ctx.shadowBlur = 10;
            ctx.fill();
          }
          break;
        }
      }
    }

    drawRef.current = draw;
    const loop = new FrameLoop(draw, () => fpsRef.current, frameDeps);
    loopRef.current = loop;
    draw(performance.now());
    loop.refresh();
    return () => {
      loop.stop();
      loopRef.current = null;
      drawRef.current = null;
    };
  }, [size, frameDeps]);

  useEffect(() => {
    stateRef.current = state;
    fpsRef.current = fps;
    levelRef.current = level;
    activityRef.current = activity;
    // One frame now (the static frame when fps is 0), then the budget.
    drawRef.current?.(performance.now());
    loopRef.current?.refresh();
  }, [state, fps, level, activity]);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden
      data-testid="hud-core-canvas"
      data-state={state}
      data-activity={state === "tool-running" ? (activity ?? "generic") : undefined}
      data-fps={fps}
      style={{ width: size, height: size }}
    />
  );
}

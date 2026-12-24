"use client";

import { useEffect, useRef } from "react";
import {
  CORE_MOTION,
  CORE_PALETTE,
  coreEnergy,
  fibonacciSphere,
  sphereWarp,
  tickShape,
  type CoreActivity,
} from "@/lib/hud/core";
import { FrameLoop, type FrameLoopDeps } from "@/lib/hud/frame-loop";
import type { HudState } from "@/lib/hud/states";

/**
 * Friday's core: the HUD's animated emblem (see `lib/hud/core.ts`). Canvas
 * 2D, dependency-free, driven by the HUD frame budget: at 0 fps (hidden
 * tab, reduced motion, battery rest) it holds no animation frame and draws
 * ONE static frame per change, which still shows the state by colour and
 * shape (the text label beside it carries it too).
 *
 * Layers, inside out: a holographic particle sphere (rippling while Friday
 * speaks, swirling while it thinks, pulsing while it waits for you) with a
 * soft inner light; two gyroscope orbits; ripples (in while listening, out
 * while speaking); the activity layer while work runs; a fine instrument
 * ring with degree numerals that becomes a radial equaliser when there is
 * a voice; six thin segment arcs (comet while thinking, amber sequence
 * while awaiting approval, broken while disconnected); a rotating text
 * ring; and a hairline rim with four brackets.
 *
 * The static rings (instrument ticks + numerals, text ring) are drawn once
 * per colour / text / size into offscreen canvases and only rotated per
 * frame, and the sphere's points are filled in four depth batches, so a
 * frame stays cheap at the 30 fps cap.
 */
export interface HudCoreProps {
  state: HudState;
  /** Frames per second allowed right now (0 = one static frame). */
  fps: number;
  level?: () => number;
  size?: number;
  /** What kind of work runs (shown only in *tool-running*). */
  activity?: CoreActivity | null;
  /** Words for the rotating text ring; empty (the default) draws no ring. */
  ringText?: string;
  /** Test seam: replace requestAnimationFrame. */
  frameDeps?: FrameLoopDeps;
}

const TAU = Math.PI * 2;
const TICKS = 120;
const SEGMENTS = 6;
const POINTS = 900;
const TILT = 0.38;
const DEPTH_BUCKETS = 4;
const FALLBACK_MONO = "ui-monospace, SFMono-Regular, Menlo, monospace";

function monoFamily(): string {
  if (typeof window === "undefined") return FALLBACK_MONO;
  const geist = getComputedStyle(document.documentElement).getPropertyValue("--font-geist-mono").trim();
  return geist ? `${geist}, ${FALLBACK_MONO}` : FALLBACK_MONO;
}

function offscreen(px: number): [HTMLCanvasElement, CanvasRenderingContext2D] | null {
  const canvas = document.createElement("canvas");
  canvas.width = px;
  canvas.height = px;
  const ctx = canvas.getContext("2d");
  return ctx ? [canvas, ctx] : null;
}

export function HudCore({
  state,
  fps,
  level,
  size = 280,
  activity = null,
  ringText = "",
  frameDeps,
}: HudCoreProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  const fpsRef = useRef(fps);
  const levelRef = useRef(level);
  const activityRef = useRef(activity);
  const textRef = useRef(ringText);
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
    const points = fibonacciSphere(POINTS);
    let family = monoFamily();
    let smoothed = 0;
    let last = start;
    let tickAngle = 0;
    let segAngle = 0;
    let yaw = 0;

    const c = size / 2;
    const R = size * 0.48;
    const sphereR = R * 0.4;

    // Offscreen rings, rebuilt only when their colour or text changes.
    let instrumentKey = "";
    let instrument: HTMLCanvasElement | null = null;
    let textKey = "";
    let textRing: HTMLCanvasElement | null = null;

    function buildInstrument(color: string) {
      const made = offscreen(size * dpr);
      if (!made) return null;
      const [off, o] = made;
      o.setTransform(dpr, 0, 0, dpr, 0, 0);
      o.strokeStyle = color;
      o.fillStyle = color;
      const inner = R * 0.7;
      for (let i = 0; i < TICKS; i += 1) {
        const a = (i / TICKS) * TAU;
        const major = i % 10 === 0;
        const len = major ? R * 0.045 : R * 0.018;
        o.globalAlpha = major ? 0.85 : 0.4;
        o.lineWidth = major ? 1.2 : 0.8;
        o.beginPath();
        o.moveTo(c + Math.cos(a) * inner, c + Math.sin(a) * inner);
        o.lineTo(c + Math.cos(a) * (inner + len), c + Math.sin(a) * (inner + len));
        o.stroke();
      }
      // Degree numerals every 30 degrees, just outside the ticks.
      o.font = `500 ${Math.max(7, Math.round(size * 0.022))}px ${family}`;
      o.textAlign = "center";
      o.textBaseline = "middle";
      o.globalAlpha = 0.55;
      for (let deg = 0; deg < 360; deg += 30) {
        const a = (deg / 360) * TAU - Math.PI / 2;
        const r = inner + R * 0.085;
        o.save();
        o.translate(c + Math.cos(a) * r, c + Math.sin(a) * r);
        o.rotate(a + Math.PI / 2);
        o.fillText(String(deg).padStart(3, "0"), 0, 0);
        o.restore();
      }
      // Inner hairline of the instrument ring.
      o.globalAlpha = 0.25;
      o.lineWidth = 0.8;
      o.beginPath();
      o.arc(c, c, inner - R * 0.02, 0, TAU);
      o.stroke();
      return off;
    }

    function buildTextRing(color: string, words: string) {
      const made = offscreen(size * dpr);
      if (!made) return null;
      const [off, o] = made;
      o.setTransform(dpr, 0, 0, dpr, 0, 0);
      const px = Math.max(7, Math.round(size * 0.02));
      o.font = `600 ${px}px ${family}`;
      o.fillStyle = color;
      o.globalAlpha = 0.5;
      o.textAlign = "center";
      o.textBaseline = "middle";
      const radius = R * 0.92;
      const unit = `F.R.I.D.A.Y.  ·  ${words.toLocaleUpperCase("tr-TR")}  ·  `;
      const charWidth = o.measureText("M").width * 1.25 || px * 0.8;
      // Whole repeats only, spaced to close the circle with no broken seam.
      const fits = Math.max(1, Math.floor((TAU * radius) / charWidth));
      const line = unit.repeat(Math.max(1, Math.floor(fits / unit.length)));
      const step = TAU / line.length;
      for (let i = 0; i < line.length; i += 1) {
        const a = i * step - Math.PI / 2;
        o.save();
        o.translate(c + Math.cos(a) * radius, c + Math.sin(a) * radius);
        o.rotate(a + Math.PI / 2);
        o.fillText(line[i]!, 0, 0);
        o.restore();
      }
      return off;
    }

    function rotated(image: HTMLCanvasElement, angle: number, alpha: number) {
      if (!ctx) return;
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.translate(c, c);
      ctx.rotate(angle);
      ctx.translate(-c, -c);
      ctx.drawImage(image, 0, 0, size, size);
      ctx.restore();
    }

    function stroke(color: string, width: number, alpha: number, glow = 0) {
      if (!ctx) return;
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.globalAlpha = alpha;
      ctx.shadowColor = color;
      ctx.shadowBlur = glow;
      ctx.stroke();
      ctx.shadowBlur = 0;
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

    function drawSphere(current: HudState, t: number, energy: number, core: string, glow: string) {
      if (!ctx) return;
      const swirl = current === "thinking" ? 1 : 0;
      const sparse = current === "disconnected";
      const scanY = Math.sin(t * 1.6) * 0.9;
      const cosT = Math.cos(TILT);
      const sinT = Math.sin(TILT);
      // Points are batched by depth: one fill per bucket.
      const buckets: number[][] = Array.from({ length: DEPTH_BUCKETS }, () => []);
      const bright: number[] = [];
      for (let i = 0; i < points.length; i += 1) {
        if (sparse && i % 3 !== 0) continue;
        const p = points[i]!;
        const lon = p.lon + yaw + swirl * 0.9 * Math.sin(t * 1.4 + p.lat * 3);
        const k = sphereWarp(current, p, t, energy, i);
        const cl = Math.cos(p.lat);
        const x = cl * Math.cos(lon);
        const y = Math.sin(p.lat);
        const z = cl * Math.sin(lon);
        const y2 = y * cosT - z * sinT;
        const z2 = y * sinT + z * cosT;
        const depth = (z2 + 1) / 2;
        const px = c + x * sphereR * k;
        const py = c - y2 * sphereR * k;
        if (current === "tool-running" && Math.abs(y - scanY) < 0.06) {
          bright.push(px, py);
          continue;
        }
        const b = Math.min(DEPTH_BUCKETS - 1, Math.floor(depth * DEPTH_BUCKETS));
        buckets[b]!.push(px, py);
      }
      const dim = current === "muted" ? 0.45 : 1;
      for (let b = 0; b < DEPTH_BUCKETS; b += 1) {
        const list = buckets[b]!;
        if (list.length === 0) continue;
        const front = b / (DEPTH_BUCKETS - 1);
        const s = 0.8 + 1.3 * front;
        ctx.beginPath();
        for (let j = 0; j < list.length; j += 2) ctx.rect(list[j]! - s / 2, list[j + 1]! - s / 2, s, s);
        ctx.fillStyle = front > 0.5 ? glow : core;
        ctx.globalAlpha = (0.18 + 0.72 * front) * (0.65 + 0.35 * energy) * dim;
        ctx.fill();
      }
      if (bright.length > 0) {
        ctx.beginPath();
        for (let j = 0; j < bright.length; j += 2) ctx.rect(bright[j]! - 1.3, bright[j + 1]! - 1.3, 2.6, 2.6);
        ctx.fillStyle = "#ffffff";
        ctx.globalAlpha = 0.95;
        ctx.fill();
      }
    }

    function drawActivity(kind: CoreActivity, t: number, glow: string, core: string) {
      if (!ctx) return;
      const r = R * 0.6;
      switch (kind) {
        case "terminal": {
          // A command sweep: a radar wedge with blips left behind.
          const sweep = t * 2.4;
          for (let k = 0; k < 12; k += 1) {
            ctx.beginPath();
            ctx.moveTo(c, c);
            ctx.arc(c, c, r, sweep - (k + 1) * 0.05, sweep - k * 0.05);
            ctx.closePath();
            ctx.fillStyle = glow;
            ctx.globalAlpha = (1 - k / 12) * 0.16;
            ctx.fill();
          }
          for (let k = 0; k < 6; k += 1) {
            const a = k * 1.9 + 0.4;
            const behind = (((sweep - a) % TAU) + TAU) % TAU;
            const [x, y] = polar(r * (0.62 + 0.06 * k), a);
            ctx.beginPath();
            ctx.arc(x, y, 1.8, 0, TAU);
            ctx.fillStyle = "#ffffff";
            ctx.globalAlpha = Math.max(0, 1 - behind / 2.5);
            ctx.fill();
          }
          break;
        }
        case "read": {
          // Data streaming in along the spokes.
          ctx.beginPath();
          for (let k = 0; k < 16; k += 1) {
            const a = (k / 16) * TAU + 0.13;
            const p = (t * 0.8 + k * 0.37) % 1;
            const [x1, y1] = polar(r * (1.05 - p * 0.4), a);
            const [x2, y2] = polar(r * (1.05 - p * 0.4) - R * 0.05, a);
            ctx.moveTo(x1, y1);
            ctx.lineTo(x2, y2);
          }
          stroke(glow, 1.6, 0.85, 6);
          break;
        }
        case "control": {
          // Target brackets locking on and releasing.
          const lock = 0.5 + 0.5 * Math.sin(t * 3);
          const br = r * (0.95 + 0.15 * lock);
          const turn = t * 0.6;
          for (let k = 0; k < 4; k += 1) {
            const a = turn + k * (Math.PI / 2) + Math.PI / 4;
            arc(br, a - 0.22, 0.44);
            stroke(glow, 2, 0.5 + 0.5 * lock, 8);
          }
          ctx.beginPath();
          const [hx1, hy1] = polar(br * 1.08, turn);
          const [hx2, hy2] = polar(br * 1.08, turn + Math.PI);
          ctx.moveTo(hx1, hy1);
          ctx.lineTo(hx2, hy2);
          stroke(core, 0.8, 0.35 * lock);
          break;
        }
        case "generic": {
          // Two satellites orbiting, each with a short trail.
          for (let s = 0; s < 2; s += 1) {
            const head = t * 2 + s * Math.PI;
            arc(r, head - 0.6, 0.6);
            stroke(core, 1.2, 0.4);
            const [x, y] = polar(r, head);
            ctx.beginPath();
            ctx.arc(x, y, 2.6, 0, TAU);
            ctx.fillStyle = "#ffffff";
            ctx.globalAlpha = 0.95;
            ctx.fill();
          }
          break;
        }
      }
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
      yaw += dt * (current === "muted" ? 0 : 0.25 + Math.abs(motion.segments) * 0.4);
      const raw = Math.max(0, Math.min(1, levelRef.current?.() ?? 0));
      smoothed = animated ? smoothed * 0.6 + raw * 0.4 : raw;
      const energy = coreEnergy(current, smoothed, t);
      const levelDriven = current === "speaking" || current === "listening";

      if (instrumentKey !== core) {
        instrument = buildInstrument(core);
        instrumentKey = core;
      }
      const words = textRef.current;
      if (textKey !== `${glow}|${words}`) {
        // No words, no ring: the full-screen HUD names the state in text
        // under the core instead.
        textRing = words ? buildTextRing(glow, words) : null;
        textKey = `${glow}|${words}`;
      }

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.globalCompositeOperation = "source-over";
      ctx.globalAlpha = 1;
      ctx.shadowBlur = 0;
      ctx.clearRect(0, 0, size, size);
      ctx.globalCompositeOperation = "lighter";

      // Soft light behind the sphere, and its bright heart.
      const halo = ctx.createRadialGradient(c, c, 0, c, c, R * 0.62);
      halo.addColorStop(0, core);
      halo.addColorStop(1, `${core}00`);
      circle(R * 0.62);
      ctx.globalAlpha = 0.08 + 0.16 * energy;
      ctx.fillStyle = halo;
      ctx.fill();
      const heart = ctx.createRadialGradient(c, c, 0, c, c, sphereR * 0.75);
      heart.addColorStop(0, "#ffffff");
      heart.addColorStop(0.3, glow);
      heart.addColorStop(1, `${core}00`);
      circle(sphereR * 0.75);
      ctx.globalAlpha = (current === "muted" ? 0.1 : 0.18) + 0.3 * energy;
      ctx.fillStyle = heart;
      ctx.fill();

      drawSphere(current, t, energy, core, glow);

      // Gyroscope orbits round the sphere.
      for (let k = 0; k < 2; k += 1) {
        const phase = yaw * (k === 0 ? 0.7 : -0.5) + k * 1.3;
        ctx.beginPath();
        ctx.ellipse(c, c, R * 0.52, R * 0.52 * Math.abs(Math.sin(phase)) + 0.5, k * 1.1 + 0.4, 0, TAU);
        stroke(glow, 0.8, 0.22 + 0.18 * energy);
      }

      // Ripples: in while listening, out while speaking.
      if (animated && levelDriven) {
        for (let k = 0; k < 3; k += 1) {
          const phase = (t * (current === "speaking" ? 0.9 : 0.6) + k / 3) % 1;
          const r = current === "speaking" ? R * (0.38 + phase * 0.3) : R * (0.68 - phase * 0.3);
          const fade = current === "speaking" ? 1 - phase : phase;
          circle(r);
          stroke(glow, 1, fade * (0.12 + 0.4 * energy));
        }
      }

      if (current === "tool-running") drawActivity(activityRef.current ?? "generic", t, glow, core);

      // Instrument ring (a rotated image) and, with a voice, its equaliser.
      if (instrument) rotated(instrument, tickAngle, 0.7 + 0.3 * energy);
      if (levelDriven) {
        const inner = R * 0.7;
        ctx.beginPath();
        for (let i = 0; i < TICKS; i += 2) {
          const a = tickAngle + (i / TICKS) * TAU;
          const len = tickShape(i, TICKS, t, energy) * R * (current === "speaking" ? 0.13 : 0.08);
          if (len < 0.5) continue;
          const [x1, y1] = polar(inner - 1, a);
          const [x2, y2] = polar(inner - 1 - len, a);
          ctx.moveTo(x1, y1);
          ctx.lineTo(x2, y2);
        }
        stroke(glow, 1.4, 0.85, 6);
      }

      // Six thin segment arcs.
      const segRadius = R * 0.84;
      const span = TAU / SEGMENTS;
      for (let i = 0; i < SEGMENTS; i += 1) {
        let alpha = 0.45 + 0.35 * energy;
        let gap = motion.gap + 0.22;
        if (current === "awaiting-approval" && animated) {
          const lit = Math.floor(t * 4) % SEGMENTS;
          alpha = i === lit ? 1 : 0.25;
        } else if ((current === "error" || current === "disconnected") && animated) {
          alpha *= 0.55 + 0.45 * Math.abs(Math.sin(t * 7 + i * 1.7));
          gap += 0.08 * Math.sin(t * 3 + i);
        }
        arc(segRadius, segAngle + i * span + (span * gap) / 2, span * (1 - gap));
        stroke(core, 2, alpha, i % 2 === 0 ? 6 : 0);
      }
      if (current === "thinking") {
        const head = t * 3.2;
        for (let k = 1; k < 5; k += 1) {
          arc(segRadius, head - k * 0.18, 0.18);
          stroke(glow, 2.4, (1 - k / 5) * 0.5);
        }
        arc(segRadius, head - 0.18, 0.18);
        stroke("#ffffff", 2.4, 0.95, 10);
      }

      // Rotating text ring, against the instrument ring.
      if (textRing) rotated(textRing, -tickAngle * 0.6, 0.9);

      // Hairline rim with four brackets.
      circle(R * 0.985);
      stroke(core, 0.6, 0.25);
      for (let k = 0; k < 4; k += 1) {
        arc(R * 0.985, k * (Math.PI / 2) - 0.09 + tickAngle * 0.3, 0.18);
        stroke(glow, 2, 0.7);
      }

      ctx.globalCompositeOperation = "source-over";
      ctx.globalAlpha = 1;
      ctx.shadowBlur = 0;
    }

    drawRef.current = draw;
    const loop = new FrameLoop(draw, () => fpsRef.current, frameDeps);
    loopRef.current = loop;
    draw(performance.now());
    loop.refresh();
    // A canvas draw does not load a web font: the rings baked before the
    // mono font arrived use the fallback, so rebuild them once it is ready.
    let cancelled = false;
    document.fonts?.ready
      .then(() => {
        if (cancelled) return;
        instrumentKey = "";
        textKey = "";
        family = monoFamily();
        draw(performance.now());
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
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
    textRef.current = ringText;
    // One frame now (the static frame when fps is 0), then the budget.
    drawRef.current?.(performance.now());
    loopRef.current?.refresh();
  }, [state, fps, level, activity, ringText]);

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

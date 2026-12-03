import type { HudTerminalItem } from "@/lib/hud/events";
import type { HudState } from "@/lib/hud/states";

/**
 * The HUD "core" (Friday's own emblem): a layered, reactor-style ring
 * system drawn on a Canvas 2D by `HudCore.tsx`. This module holds the pure
 * parts -- which kind of work is running, the per-state palette and motion,
 * and the energy that drives the rings -- so they are unit-tested without a
 * canvas.
 *
 * The design is Friday's own: concentric tick, segment and dash rings
 * around a glowing hexagonal lens, on a dark well so the glow reads the same
 * in both themes. Each state has its own motion; while work runs, an
 * activity layer shows WHAT kind of work it is (a command sweep, data
 * streaming in, an app being driven, or a generic tool orbit).
 */

/** What kind of work the activity layer shows while a tool runs. */
export type CoreActivity = "terminal" | "read" | "control" | "generic";

export const CORE_ACTIVITIES: readonly CoreActivity[] = ["terminal", "read", "control", "generic"];

/**
 * A node capability id (`repo.command.run`, `ax.press`, ...) -> its kind.
 * Kept in step with backend/nodes/capabilities/v1, v2 and v2/recipes by
 * `core.test.ts`, which reads every manifest id; an unknown id is generic.
 */
export function activityForCapability(capability: string): CoreActivity {
  const id = capability.toLowerCase();
  if (id.startsWith("repo.") || id.startsWith("git.") || id.startsWith("terminal.")) return "terminal";
  if (id.startsWith("apps.frontmost") || id.startsWith("windows.")) return "read";
  if (id.startsWith("apps.") || id.startsWith("ax.") || id.startsWith("applescript.")) return "control";
  if (id.startsWith("claude.") || id.startsWith("codex.") || id.startsWith("usage.")) return "read";
  return "generic";
}

/**
 * The running work's kind: the newest running node action decides; a
 * server-side tool with no node action shows the generic orbit; nothing
 * running -> null.
 */
export function activityFor(
  items: readonly Pick<HudTerminalItem, "capability" | "running">[] | null | undefined,
  toolsRunning: number,
): CoreActivity | null {
  const running = (items ?? []).find((item) => item.running);
  if (running) return activityForCapability(running.capability);
  return toolsRunning > 0 ? "generic" : null;
}

/**
 * Core colours per state: [core, glow], drawn on the dark well. Always
 * 6-digit `#rrggbb`: the renderer appends `00` for its fade-out stops.
 */
export const CORE_PALETTE: Record<HudState, readonly [string, string]> = {
  idle: ["#22d3ee", "#a5f3fc"],
  armed: ["#2dd4bf", "#99f6e4"],
  listening: ["#818cf8", "#c7d2fe"],
  thinking: ["#a78bfa", "#ddd6fe"],
  "tool-running": ["#60a5fa", "#bfdbfe"],
  "awaiting-approval": ["#fbbf24", "#fde68a"],
  speaking: ["#67e8f9", "#ecfeff"],
  error: ["#f87171", "#fecaca"],
  muted: ["#71717a", "#a1a1aa"],
  disconnected: ["#f472b6", "#fbcfe8"],
  "offline-local": ["#a3e635", "#d9f99d"],
};

export interface CoreMotion {
  /** Outer tick ring, radians per second (sign = direction). */
  ticks: number;
  /** Segment ring, radians per second. */
  segments: number;
  /** Resting energy 0..1 (glow, core size) when no live level drives it. */
  energy: number;
  /** Segment-ring gap fraction 0..1 (wider = more broken). */
  gap: number;
}

export const CORE_MOTION: Record<HudState, CoreMotion> = {
  idle: { ticks: 0.05, segments: -0.08, energy: 0.35, gap: 0.12 },
  armed: { ticks: 0.08, segments: -0.12, energy: 0.45, gap: 0.12 },
  listening: { ticks: 0.12, segments: -0.2, energy: 0.55, gap: 0.1 },
  thinking: { ticks: 0.35, segments: -0.9, energy: 0.6, gap: 0.14 },
  "tool-running": { ticks: 0.25, segments: -0.6, energy: 0.65, gap: 0.12 },
  "awaiting-approval": { ticks: 0.06, segments: 0, energy: 0.5, gap: 0.12 },
  speaking: { ticks: 0.15, segments: -0.3, energy: 0.7, gap: 0.1 },
  error: { ticks: 0, segments: 0, energy: 0.45, gap: 0.3 },
  muted: { ticks: 0, segments: 0, energy: 0.15, gap: 0.12 },
  disconnected: { ticks: 0.02, segments: 0, energy: 0.25, gap: 0.45 },
  "offline-local": { ticks: 0.04, segments: -0.06, energy: 0.35, gap: 0.12 },
};

function clamp01(n: number) {
  return Number.isFinite(n) ? Math.min(1, Math.max(0, n)) : 0;
}

/**
 * A speech-like envelope 0..1 (syllables ~4-6 Hz under a slower phrase
 * contour), used for *speaking* only when no live audio level reaches this
 * tab (the Mac node is the one talking). Deterministic in `t`.
 */
export function speechEnvelope(t: number): number {
  const syllable = Math.abs(Math.sin(t * Math.PI * 4.7)) * 0.65 + Math.abs(Math.sin(t * Math.PI * 2.9 + 1.3)) * 0.35;
  const phrase = 0.55 + 0.45 * Math.sin(t * 0.9 + 0.4);
  return clamp01(syllable * phrase);
}

/**
 * The energy that drives the rings this frame. In *listening* and
 * *speaking* a live level wins (real signals); *speaking* without one falls
 * back to `speechEnvelope` so a talking Friday always looks like it talks.
 * Elsewhere: the state's resting energy with a slow breath.
 */
export function coreEnergy(state: HudState, level: number, t: number): number {
  const live = clamp01(level);
  const base = CORE_MOTION[state].energy;
  if (state === "speaking") {
    const drive = live > 0.02 ? live : speechEnvelope(t);
    return clamp01(0.35 + drive * 0.65);
  }
  if (state === "listening") return clamp01(base * 0.6 + live * 0.8);
  if (state === "muted" || state === "error" || state === "disconnected") return base;
  return clamp01(base + 0.08 * Math.sin(t * 1.3));
}

/**
 * One tick's length factor 0..1 for the radial equaliser (outer ring), at
 * angle index `i` of `count`: a smooth travelling shape scaled by the
 * energy, so speech reads as a moving waveform around the ring.
 */
export function tickShape(i: number, count: number, t: number, energy: number): number {
  const a = (i / count) * Math.PI * 2;
  const wave =
    0.5 + 0.3 * Math.sin(a * 3 + t * 5.1) + 0.2 * Math.sin(a * 7 - t * 3.7) * Math.sin(a * 2 + t * 1.3);
  return clamp01(wave * energy);
}

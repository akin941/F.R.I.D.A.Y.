import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  activityFor,
  activityForCapability,
  CORE_MOTION,
  CORE_PALETTE,
  coreEnergy,
  fibonacciSphere,
  hash01,
  speechEnvelope,
  sphereWarp,
  tickShape,
} from "@/lib/hud/core";
import { HUD_STATES } from "@/lib/hud/states";

describe("activityForCapability", () => {
  it.each([
    ["repo.command.run", "terminal"],
    ["git.status", "terminal"],
    ["claude.sessions.list", "read"],
    ["codex.transcripts.owner_turns", "read"],
    ["usage.ccusage", "read"],
    ["windows.list", "read"],
    ["apps.frontmost", "read"],
    ["apps.open", "control"],
    ["apps.focus", "control"],
    ["ax.press", "control"],
    ["ax.type_text", "control"],
    ["applescript.recipe.run", "control"],
    ["something.new", "generic"],
    ["", "generic"],
  ])("%s -> %s", (capability, kind) => {
    expect(activityForCapability(capability)).toBe(kind);
  });
});

// Every node capability the backend ships, with the kind the core shows.
// The test below fails when a manifest is added or removed without this
// table (and so the mapping) being reviewed.
const SHIPPED: Record<string, string> = {
  "apps.frontmost": "read",
  "claude.sessions.list": "read",
  "claude.sessions.read": "read",
  "claude.transcripts.owner_turns": "read",
  "codex.threads.list": "read",
  "codex.threads.read": "read",
  "codex.transcripts.owner_turns": "read",
  "git.status": "terminal",
  "usage.ccusage": "read",
  "windows.list": "read",
  "applescript.recipe.run": "control",
  "apps.focus": "control",
  "apps.open": "control",
  "ax.press": "control",
  "ax.type_text": "control",
  "repo.command.run": "terminal",
  "finder.reveal_repo": "generic",
  "music.next_track": "generic",
  "music.play_pause": "generic",
  "system.volume_set": "generic",
  "terminal.open_repo": "terminal",
};

function shippedIds(): string[] {
  const root = path.resolve(__dirname, "../../../../backend/nodes/capabilities");
  const dirs = ["v1", "v2", "v2/recipes"].map((d) => path.join(root, d));
  return dirs.flatMap((dir) =>
    readdirSync(dir)
      .filter((name) => name.endsWith(".json"))
      .map((name) => (JSON.parse(readFileSync(path.join(dir, name), "utf8")) as { name: string }).name),
  );
}

describe("the shipped capability manifests", () => {
  it("are all in the mapping table", () => {
    expect(shippedIds().sort()).toEqual(Object.keys(SHIPPED).sort());
  });

  it.each(Object.entries(SHIPPED))("%s shows as %s", (id, kind) => {
    expect(activityForCapability(id)).toBe(kind);
  });
});

describe("activityFor", () => {
  it("the first running node action decides", () => {
    expect(
      activityFor(
        [
          { capability: "apps.open", running: false },
          { capability: "repo.command.run", running: true },
          { capability: "ax.press", running: true },
        ],
        0,
      ),
    ).toBe("terminal");
  });

  it("a server tool without a node action is generic", () => {
    expect(activityFor([{ capability: "repo.command.run", running: false }], 2)).toBe("generic");
    expect(activityFor(null, 1)).toBe("generic");
  });

  it("nothing running -> null", () => {
    expect(activityFor(undefined, 0)).toBeNull();
    expect(activityFor([], 0)).toBeNull();
  });
});

describe("palette and motion", () => {
  it("cover every HUD state", () => {
    for (const state of HUD_STATES) {
      expect(CORE_PALETTE[state]).toHaveLength(2);
      for (const colour of CORE_PALETTE[state]) expect(colour).toMatch(/^#[0-9a-f]{6}$/);
      expect(CORE_MOTION[state]).toBeDefined();
    }
  });

  it("muted, error and an approval wait hold the segment ring still", () => {
    expect(CORE_MOTION.muted.segments).toBe(0);
    expect(CORE_MOTION.error.segments).toBe(0);
    expect(CORE_MOTION["awaiting-approval"].segments).toBe(0);
  });
});

describe("energy", () => {
  it("speechEnvelope stays in 0..1 and moves", () => {
    const samples = Array.from({ length: 200 }, (_, i) => speechEnvelope(i * 0.033));
    for (const v of samples) {
      expect(v).toBeGreaterThanOrEqual(0);
      expect(v).toBeLessThanOrEqual(1);
    }
    expect(Math.max(...samples) - Math.min(...samples)).toBeGreaterThan(0.4);
  });

  it("speaking follows a live level when there is one", () => {
    expect(coreEnergy("speaking", 1, 0)).toBeCloseTo(1);
    expect(coreEnergy("speaking", 0.5, 0)).toBeCloseTo(0.35 + 0.5 * 0.65);
  });

  it("speaking without a live level uses the speech envelope", () => {
    const t = 0.37;
    expect(coreEnergy("speaking", 0, t)).toBeCloseTo(0.35 + speechEnvelope(t) * 0.65);
  });

  it("listening rises with the mic level", () => {
    expect(coreEnergy("listening", 0.9, 0)).toBeGreaterThan(coreEnergy("listening", 0, 0));
  });

  it("muted, error and disconnected are steady", () => {
    for (const state of ["muted", "error", "disconnected"] as const) {
      expect(coreEnergy(state, 1, 0)).toBe(coreEnergy(state, 0, 5));
    }
  });

  it("every state's energy is in 0..1, also for bad levels", () => {
    for (const state of HUD_STATES) {
      for (const level of [-1, 0, 0.5, 2, Number.NaN]) {
        const e = coreEnergy(state, level, 1.7);
        expect(e).toBeGreaterThanOrEqual(0);
        expect(e).toBeLessThanOrEqual(1);
      }
    }
  });

  it("tickShape is 0 at zero energy and bounded", () => {
    expect(tickShape(3, 72, 1, 0)).toBe(0);
    for (let i = 0; i < 72; i += 1) {
      const v = tickShape(i, 72, 2.2, 1);
      expect(v).toBeGreaterThanOrEqual(0);
      expect(v).toBeLessThanOrEqual(1);
    }
  });
});

describe("the hologram sphere", () => {
  it("fibonacciSphere spreads n points over both hemispheres", () => {
    const points = fibonacciSphere(900);
    expect(points).toHaveLength(900);
    const north = points.filter((p) => p.lat > 0).length;
    expect(Math.abs(north - 450)).toBeLessThanOrEqual(1);
    for (const p of points) {
      expect(Math.abs(p.lat)).toBeLessThanOrEqual(Math.PI / 2);
    }
    expect(fibonacciSphere(0)).toEqual([]);
  });

  it("sphereWarp stays within the drawable band for every state", () => {
    const points = fibonacciSphere(200);
    for (const state of HUD_STATES) {
      for (const t of [0, 0.4, 3.7, 12.2]) {
        for (const energy of [0, 0.5, 1]) {
          points.forEach((p, i) => {
            const k = sphereWarp(state, p, t, energy, i);
            expect(k).toBeGreaterThan(0.7);
            expect(k).toBeLessThan(1.4);
          });
        }
      }
    }
  });

  it("speaking moves the surface more as the energy rises", () => {
    const points = fibonacciSphere(300);
    const spread = (energy: number) =>
      Math.max(...points.map((p) => Math.abs(sphereWarp("speaking", p, 1.3, energy) - 1)));
    expect(spread(1)).toBeGreaterThan(spread(0) * 2);
  });

  it("muted and disconnected hold the sphere still", () => {
    const p = fibonacciSphere(10)[3]!;
    expect(sphereWarp("muted", p, 5, 1)).toBe(1);
    expect(sphereWarp("disconnected", p, 5, 1)).toBe(1);
  });

  it("hash01 is deterministic and in 0..1", () => {
    expect(hash01(3, 7)).toBe(hash01(3, 7));
    for (let i = 0; i < 50; i += 1) {
      const v = hash01(i, i * 3);
      expect(v).toBeGreaterThanOrEqual(0);
      expect(v).toBeLessThan(1);
    }
  });
});

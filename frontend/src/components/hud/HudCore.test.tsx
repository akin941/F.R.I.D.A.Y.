import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { HudCore } from "@/components/hud/HudCore";
import { HudOrb } from "@/components/hud/HudOrb";
import type { FrameLoopDeps } from "@/lib/hud/frame-loop";
import { HUD_STATES } from "@/lib/hud/states";

vi.mock("@/components/hud/orb/HudOrbGL", () => ({
  default: ({ dark }: { dark?: boolean }) => <div data-testid="hud-orb-gl-stub" data-dark={String(dark)} />,
}));

function fake2d() {
  const gradient = { addColorStop: vi.fn() };
  return {
    setTransform: vi.fn(),
    scale: vi.fn(),
    lineCap: "butt",
    clearRect: vi.fn(),
    beginPath: vi.fn(),
    closePath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    arc: vi.fn(),
    stroke: vi.fn(),
    fill: vi.fn(),
    createRadialGradient: vi.fn(() => gradient),
    ellipse: vi.fn(),
    rect: vi.fn(),
    save: vi.fn(),
    restore: vi.fn(),
    translate: vi.fn(),
    rotate: vi.fn(),
    drawImage: vi.fn(),
    fillText: vi.fn(),
    measureText: vi.fn(() => ({ width: 6 })),
    font: "",
    textAlign: "start",
    textBaseline: "alphabetic",
    globalAlpha: 1,
    globalCompositeOperation: "source-over",
    shadowBlur: 0,
    shadowColor: "",
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
  };
}

function fakeRaf() {
  const pending = new Map<number, FrameRequestCallback>();
  let id = 0;
  let now = 0;
  const deps: FrameLoopDeps = {
    raf: (cb) => {
      pending.set(++id, cb);
      return id;
    },
    caf: (handle) => {
      pending.delete(handle);
    },
  };
  return {
    deps,
    pending,
    tick(frames: number) {
      for (let i = 0; i < frames; i += 1) {
        now += 1000 / 60;
        const cbs = [...pending.values()];
        pending.clear();
        cbs.forEach((cb) => cb(now));
      }
    },
  };
}

let ctx: ReturnType<typeof fake2d>;

beforeEach(() => {
  ctx = fake2d();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(((kind: string) =>
    kind === "2d" ? ctx : null) as unknown as HTMLCanvasElement["getContext"]);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("HudCore", () => {
  it.each(HUD_STATES)("draws a frame for %s without throwing", (state) => {
    const raf = fakeRaf();
    render(<HudCore state={state} fps={30} level={() => 0.6} activity="terminal" frameDeps={raf.deps} />);
    raf.tick(4);
    expect(ctx.clearRect).toHaveBeenCalled();
    expect(ctx.stroke).toHaveBeenCalled();
    // Canvas state is always reset at the end of a frame.
    expect(ctx.globalCompositeOperation).toBe("source-over");
    expect(ctx.shadowBlur).toBe(0);
    expect(ctx.globalAlpha).toBe(1);
  });

  it.each(["terminal", "read", "control", "generic"] as const)("draws the %s activity layer", (activity) => {
    const raf = fakeRaf();
    render(<HudCore state="tool-running" fps={30} activity={activity} frameDeps={raf.deps} />);
    raf.tick(3);
    expect(screen.getByTestId("hud-core-canvas")).toHaveAttribute("data-activity", activity);
  });

  it("shows no activity outside tool-running", () => {
    render(<HudCore state="speaking" fps={0} activity="read" frameDeps={fakeRaf().deps} />);
    expect(screen.getByTestId("hud-core-canvas")).not.toHaveAttribute("data-activity");
  });

  it("holds no animation frame at 0 fps but still draws one static frame", () => {
    const raf = fakeRaf();
    render(<HudCore state="thinking" fps={0} frameDeps={raf.deps} />);
    expect(raf.pending.size).toBe(0);
    expect(ctx.clearRect).toHaveBeenCalled();
    const drawn = ctx.clearRect.mock.calls.length;
    raf.tick(10);
    expect(ctx.clearRect.mock.calls.length).toBe(drawn);
  });

  it("re-arms the animation frame when the budget goes from 0 to 30 fps, and drops it again", () => {
    const raf = fakeRaf();
    const { rerender } = render(<HudCore state="idle" fps={0} frameDeps={raf.deps} />);
    expect(raf.pending.size).toBe(0);
    rerender(<HudCore state="thinking" fps={30} frameDeps={raf.deps} />);
    expect(raf.pending.size).toBe(1);
    const before = ctx.clearRect.mock.calls.length;
    raf.tick(6);
    expect(ctx.clearRect.mock.calls.length).toBeGreaterThan(before);
    rerender(<HudCore state="thinking" fps={0} frameDeps={raf.deps} />);
    expect(raf.pending.size).toBe(0);
  });

  it("redraws on a state change at 0 fps", () => {
    const raf = fakeRaf();
    const { rerender } = render(<HudCore state="idle" fps={0} frameDeps={raf.deps} />);
    const before = ctx.clearRect.mock.calls.length;
    rerender(<HudCore state="awaiting-approval" fps={0} frameDeps={raf.deps} />);
    expect(ctx.clearRect.mock.calls.length).toBeGreaterThan(before);
    expect(screen.getByTestId("hud-core-canvas")).toHaveAttribute("data-state", "awaiting-approval");
  });

  it("reads the live level while animating", () => {
    const raf = fakeRaf();
    const level = vi.fn(() => 0.8);
    render(<HudCore state="speaking" fps={30} level={level} frameDeps={raf.deps} />);
    raf.tick(3);
    expect(level).toHaveBeenCalled();
  });
});

describe("HudCore layers", () => {
  it("draws the sphere in depth batches, not one fill per point", () => {
    render(<HudCore state="idle" fps={0} frameDeps={fakeRaf().deps} />);
    // 900 points become a handful of fills per frame.
    expect(ctx.rect.mock.calls.length).toBeGreaterThan(800);
    expect(ctx.fill.mock.calls.length).toBeLessThan(60);
  });

  it("builds the static rings once and only rotates them per frame", () => {
    const raf = fakeRaf();
    render(<HudCore state="idle" fps={30} ringText="Boşta" frameDeps={raf.deps} />);
    const texts = ctx.fillText.mock.calls.length;
    expect(texts).toBeGreaterThan(12);
    raf.tick(6);
    expect(ctx.fillText.mock.calls.length).toBe(texts);
    expect(ctx.drawImage).toHaveBeenCalled();
  });

  it("draws no text ring without words (the default)", () => {
    const raf = fakeRaf();
    const { rerender } = render(<HudCore state="idle" fps={0} frameDeps={raf.deps} />);
    // Only the instrument ring's numerals are text: no F.R.I.D.A.Y. letters.
    expect(ctx.fillText.mock.calls.some(([ch]) => ch === "F")).toBe(false);
    rerender(<HudCore state="idle" fps={0} ringText="Boşta" frameDeps={raf.deps} />);
    expect(ctx.fillText.mock.calls.some(([ch]) => ch === "F")).toBe(true);
  });

  it("rebuilds the text ring when the words change", () => {
    const raf = fakeRaf();
    const { rerender } = render(<HudCore state="idle" fps={0} ringText="Boşta" frameDeps={raf.deps} />);
    const before = ctx.fillText.mock.calls.length;
    rerender(<HudCore state="idle" fps={0} ringText="Dinliyor" frameDeps={raf.deps} />);
    expect(ctx.fillText.mock.calls.length).toBeGreaterThan(before);
    expect(ctx.fillText.mock.calls.some(([ch]) => ch === "N")).toBe(true);
  });
});

describe("HudCore rebuilds", () => {
  it("rebuilds the instrument ring when the state colour changes", () => {
    const raf = fakeRaf();
    const { rerender } = render(<HudCore state="idle" fps={0} frameDeps={raf.deps} />);
    const numerals = () => ctx.fillText.mock.calls.filter(([text]) => text === "030").length;
    const before = numerals();
    rerender(<HudCore state="error" fps={0} frameDeps={raf.deps} />);
    expect(numerals()).toBe(before + 1);
  });

  it("rebuilds everything when the size changes", () => {
    const raf = fakeRaf();
    const { rerender } = render(<HudCore state="idle" fps={0} size={300} frameDeps={raf.deps} />);
    const numerals = () => ctx.fillText.mock.calls.filter(([text]) => text === "030").length;
    const before = numerals();
    rerender(<HudCore state="idle" fps={0} size={400} frameDeps={raf.deps} />);
    expect(numerals()).toBeGreaterThan(before);
    expect(screen.getByTestId("hud-core-canvas").style.width).toBe("400px");
  });

  it("at 0 fps draws the rotated rings in its static frame and holds no rAF", () => {
    const raf = fakeRaf();
    render(<HudCore state="speaking" fps={0} frameDeps={raf.deps} />);
    expect(ctx.drawImage).toHaveBeenCalled();
    const images = ctx.drawImage.mock.calls.length;
    raf.tick(5);
    expect(raf.pending.size).toBe(0);
    expect(ctx.drawImage.mock.calls.length).toBe(images);
  });

  it("rebuilds the rings once the web fonts are ready", async () => {
    let ready: () => void = () => undefined;
    const fonts = { ready: new Promise<void>((resolve) => (ready = resolve)) };
    Object.defineProperty(document, "fonts", { value: fonts, configurable: true });
    try {
      render(<HudCore state="idle" fps={0} ringText="Boşta" frameDeps={fakeRaf().deps} />);
      const before = ctx.fillText.mock.calls.length;
      ready();
      await fonts.ready;
      await Promise.resolve();
      expect(ctx.fillText.mock.calls.length).toBeGreaterThan(before);
    } finally {
      delete (document as { fonts?: unknown }).fonts;
    }
  });
});

describe("HudOrb core variant", () => {
  it("renders the core, also under reduced motion, and never probes WebGL", () => {
    const probe = vi.fn(() => true);
    render(<HudOrb state="idle" fps={0} reducedMotion variant="core" webglAvailable={probe} />);
    expect(screen.getByTestId("hud-orb")).toHaveAttribute("data-renderer", "core");
    expect(screen.getByTestId("hud-core-canvas")).toBeInTheDocument();
    expect(screen.queryByTestId("hud-orb-gl-stub")).toBeNull();
    expect(probe).not.toHaveBeenCalled();
  });

  it("the classic orb on the HUD is told its background is dark, whatever the site theme", async () => {
    document.documentElement.classList.remove("dark");
    render(<HudOrb state="idle" fps={30} reducedMotion={false} variant="classic" dark webglAvailable={() => true} />);
    expect(await screen.findByTestId("hud-orb-gl-stub")).toHaveAttribute("data-dark", "true");
  });

  it("passes the activity through", () => {
    render(<HudOrb state="tool-running" fps={0} reducedMotion={false} variant="core" activity="control" />);
    expect(screen.getByTestId("hud-core-canvas")).toHaveAttribute("data-activity", "control");
  });
});

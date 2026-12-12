import { afterEach, describe, expect, it, vi } from "vitest";
import * as THREE from "three";

// Phase 7b D11/D12: the stage's snapshot. The encoder is mocked (its own
// test covers the 2D compositing: the background is filled before the
// WebGL canvas is drawn); here: one 1024 x 1024 frame, the labels hidden
// while it is taken, `encodeCanvas` called once, in the same task as the
// render, with PNG and the solid background -- and everything restored.

const encoder = vi.hoisted(() => ({ encodeCanvas: vi.fn() }));
vi.mock("@/lib/workshop/encode-image", async (original) => ({
  ...(await original<typeof import("@/lib/workshop/encode-image")>()),
  encodeCanvas: encoder.encodeCanvas,
}));

const { SNAPSHOT_SIZE, takeSnapshot } = await import("@/components/workshop/stage/StageGL");

function fakeGl() {
  const state = { width: 640, height: 400, ratio: 2, rendered: [] as string[] };
  const canvas = document.createElement("canvas");
  const gl = {
    domElement: canvas,
    getSize: (target: THREE.Vector2) => target.set(state.width, state.height),
    getPixelRatio: () => state.ratio,
    setPixelRatio: vi.fn((ratio: number) => {
      state.ratio = ratio;
    }),
    setSize: vi.fn((width: number, height: number) => {
      state.width = width;
      state.height = height;
    }),
    render: vi.fn(() => {
      state.rendered.push(`${state.width}x${state.height}@${state.ratio}`);
    }),
  };
  return { gl, state, canvas };
}

afterEach(() => encoder.encodeCanvas.mockReset());

describe("takeSnapshot", () => {
  it("renders one 1024 x 1024 frame with the labels hidden and encodes it once", async () => {
    const { gl, state, canvas } = fakeGl();
    const camera = new THREE.PerspectiveCamera(40, 1.6);
    const labels = [document.createElement("span"), document.createElement("span")];
    labels[1]!.style.visibility = "visible";
    const seen: { labels: string[]; rendered: string[]; aspect: number }[] = [];
    const blob = new File(["png"], "snapshot.png", { type: "image/png" });
    encoder.encodeCanvas.mockImplementation(() => {
      seen.push({
        labels: labels.map((label) => label.style.visibility),
        rendered: [...state.rendered],
        aspect: camera.aspect,
      });
      return Promise.resolve(blob);
    });

    const result = await takeSnapshot({ gl, scene: new THREE.Scene(), camera, labels }, "#8a8f98");

    expect(result).toBe(blob);
    expect(SNAPSHOT_SIZE).toBe(1024);
    expect(gl.render).toHaveBeenCalledTimes(1);
    expect(encoder.encodeCanvas).toHaveBeenCalledTimes(1);
    expect(encoder.encodeCanvas).toHaveBeenCalledWith(canvas, { type: "image/png", background: "#8a8f98" });
    // At encode time: the frame was rendered at 1024 x 1024 @1, square, labels hidden.
    expect(seen).toEqual([{ labels: ["hidden", "hidden"], rendered: ["1024x1024@1"], aspect: 1 }]);
    // Afterwards everything is as it was.
    expect([state.width, state.height, state.ratio]).toEqual([640, 400, 2]);
    expect(camera.aspect).toBe(1.6);
    expect(labels.map((label) => label.style.visibility)).toEqual(["", "visible"]);
  });

  it("restores the view when encoding fails", async () => {
    const { gl, state } = fakeGl();
    const camera = new THREE.PerspectiveCamera(40, 1.6);
    const label = document.createElement("span");
    encoder.encodeCanvas.mockImplementation(() => {
      throw new Error("no 2d context");
    });
    await expect(
      takeSnapshot({ gl, scene: new THREE.Scene(), camera, labels: [label] }, "#8a8f98"),
    ).rejects.toThrow("no 2d context");
    expect([state.width, state.height, state.ratio]).toEqual([640, 400, 2]);
    expect(camera.aspect).toBe(1.6);
    expect(label.style.visibility).toBe("");
  });

  it("restores size, pixel ratio, aspect and labels after a rejected encode", async () => {
    const { gl, state } = fakeGl();
    const camera = new THREE.PerspectiveCamera(40, 1.6);
    const labels = [document.createElement("span"), document.createElement("span")];
    labels[0]!.style.visibility = "visible";
    let during: { size: number[]; labels: string[]; aspect: number } | null = null;
    encoder.encodeCanvas.mockImplementation(() => {
      during = {
        size: [state.width, state.height, state.ratio],
        labels: labels.map((label) => label.style.visibility),
        aspect: camera.aspect,
      };
      // The asynchronous path: the encoder resolved to nothing.
      return Promise.reject(new Error("encode returned null"));
    });

    await expect(
      takeSnapshot({ gl, scene: new THREE.Scene(), camera, labels }, "#8a8f98"),
    ).rejects.toThrow("encode returned null");

    expect(during).toEqual({ size: [1024, 1024, 1], labels: ["hidden", "hidden"], aspect: 1 });
    expect([state.width, state.height, state.ratio]).toEqual([640, 400, 2]);
    expect(gl.setSize).toHaveBeenLastCalledWith(640, 400, false);
    expect(gl.setPixelRatio).toHaveBeenLastCalledWith(2);
    expect(camera.aspect).toBe(1.6);
    expect(camera.projectionMatrix.equals(new THREE.PerspectiveCamera(40, 1.6).projectionMatrix)).toBe(true);
    expect(labels.map((label) => label.style.visibility)).toEqual(["visible", ""]);
    expect(gl.render).toHaveBeenCalledTimes(1);
  });
});

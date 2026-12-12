import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  BACKGROUND,
  MAX_ENCODED_BYTES,
  MAX_LONG_SIDE,
  UndecodableImageError,
  encodeCanvas,
  encodeImage,
  scaledSize,
} from "@/lib/workshop/encode-image";

/**
 * Phase 7b D12: the picture encoder, with the browser's decoder and canvas
 * mocked (jsdom has neither). This file mocks the very APIs the Workshop
 * drill bans, so the drill excludes it by its exact path.
 */

interface FakeContext {
  fillStyle: string;
  fillRect: ReturnType<typeof vi.fn>;
  drawImage: ReturnType<typeof vi.fn>;
}

let contexts: FakeContext[];
let encodedAs: { type: string; quality: unknown }[];

beforeEach(() => {
  contexts = [];
  encodedAs = [];
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function () {
    const context: FakeContext = { fillStyle: "", fillRect: vi.fn(), drawImage: vi.fn() };
    contexts.push(context);
    return context as unknown as CanvasRenderingContext2D;
  } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(function (
    this: HTMLCanvasElement,
    callback: BlobCallback,
    type?: string,
    quality?: unknown,
  ) {
    encodedAs.push({ type: type ?? "", quality });
    callback(new File([`${this.width}x${this.height}`], "out", { type }));
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function bitmap(width: number, height: number) {
  return { width, height, close: vi.fn() };
}

describe("scaledSize", () => {
  it.each([
    [4000, 3000, 2048, 1536],
    [3000, 4000, 1536, 2048],
    [1000, 800, 1000, 800],
    [2048, 10, 2048, 10],
    [9000, 1, 2048, 1],
  ])("%i x %i -> %i x %i", (w, h, ew, eh) => {
    expect(scaledSize(w, h)).toEqual({ width: ew, height: eh });
  });

  it("refuses an empty picture", () => {
    expect(() => scaledSize(0, 0)).toThrow(UndecodableImageError);
  });
});

describe("encodeImage", () => {
  it("decodes upright, scales to a long side of at most 2048 and re-encodes as JPEG 0.9", async () => {
    const decoded = bitmap(4032, 3024);
    const decoder = vi.fn().mockResolvedValue(decoded);
    vi.stubGlobal("createImageBitmap", decoder);
    const file = new File(["jpeg bytes"], "IMG_1.jpg", { type: "image/jpeg" });
    const result = await encodeImage(file);
    expect(decoder).toHaveBeenCalledWith(file, { imageOrientation: "from-image" });
    expect(result.type).toBe("image/jpeg");
    expect(Math.max(result.width, result.height)).toBe(MAX_LONG_SIDE);
    expect(result).toMatchObject({ width: 2048, height: 1536 });
    expect(encodedAs).toEqual([{ type: "image/jpeg", quality: 0.9 }]);
    expect(contexts[0]!.drawImage).toHaveBeenCalledWith(decoded, 0, 0, 2048, 1536);
    expect(contexts[0]!.fillRect).toHaveBeenCalled(); // white under a JPEG
    expect(result.blob).toBeInstanceOf(Blob);
    expect(result.blob.type).toBe("image/jpeg");
    expect(decoded.close).toHaveBeenCalled();
  });

  it("keeps a PNG a PNG, flattened onto a solid background first", async () => {
    const decoded = bitmap(640, 480);
    vi.stubGlobal("createImageBitmap", vi.fn().mockResolvedValue(decoded));
    const result = await encodeImage(new File(["png"], "plan.png", { type: "image/png" }));
    expect(result).toMatchObject({ type: "image/png", width: 640, height: 480 });
    expect(encodedAs).toEqual([{ type: "image/png", quality: undefined }]);
    const context = contexts[0]!;
    expect(context.fillStyle).toBe(BACKGROUND);
    expect(context.fillRect).toHaveBeenCalledWith(0, 0, 640, 480);
    // The background is painted before the picture, so no transparency is left.
    expect(context.fillRect.mock.invocationCallOrder[0]!).toBeLessThan(
      context.drawImage.mock.invocationCallOrder[0]!,
    );
    expect(context.drawImage).toHaveBeenCalledWith(decoded, 0, 0, 640, 480);
  });

  it("redoes an oversized PNG as JPEG from the same canvas", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn().mockResolvedValue(bitmap(2048, 2048)));
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(function (
      callback: BlobCallback,
      type?: string,
      quality?: unknown,
    ) {
      encodedAs.push({ type: type ?? "", quality });
      const size = type === "image/png" ? MAX_ENCODED_BYTES + 1 : 1000;
      callback(new File([new Uint8Array(size)], "out", { type }));
    });
    const result = await encodeImage(new File(["png"], "scan.png", { type: "image/png" }));
    expect(encodedAs).toEqual([
      { type: "image/png", quality: undefined },
      { type: "image/jpeg", quality: 0.9 },
    ]);
    expect(result.type).toBe("image/jpeg");
    expect(result.blob.size).toBe(1000);
    expect(contexts).toHaveLength(1); // drawn once
  });

  it("refuses what the browser cannot decode (HEIC)", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn().mockRejectedValue(new DOMException("bad", "InvalidStateError")));
    await expect(encodeImage(new File(["heic"], "IMG.HEIC", { type: "image/heic" }))).rejects.toBeInstanceOf(
      UndecodableImageError,
    );
    expect(encodedAs).toEqual([]);
  });
});

describe("encodeCanvas", () => {
  it("composites onto a solid background on a second canvas", async () => {
    const canvas = document.createElement("canvas");
    canvas.width = 1024;
    canvas.height = 1024;
    const blob = await encodeCanvas(canvas, { background: "#202020" });
    expect(contexts).toHaveLength(1);
    expect(contexts[0]!.fillStyle).toBe("#202020");
    expect(contexts[0]!.drawImage).toHaveBeenCalledWith(canvas, 0, 0);
    expect(blob.type).toBe("image/jpeg");
  });

  it("rejects when the browser produces nothing", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((callback: BlobCallback) => callback(null));
    await expect(encodeCanvas(document.createElement("canvas"))).rejects.toBeInstanceOf(UndecodableImageError);
  });
});

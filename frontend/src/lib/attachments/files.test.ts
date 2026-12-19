import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MAX_LONG_SIDE, MAX_SOURCE_BYTES, UndecodablePictureError } from "@/lib/attachments/encode-picture";
import {
  DEFAULT_LIMITS,
  FileTooLargeError,
  acceptedFiles,
  attachmentKind,
  prepareUpload,
} from "@/lib/attachments/files";

/** Phase 22 D15: what the composer takes and what it uploads. jsdom has
 *  neither a picture decoder nor a canvas, so both are mocked. */

let drawn: { width: number; height: number; type: string; fill: string }[];
let sizes: Record<string, number>;

beforeEach(() => {
  drawn = [];
  sizes = {};
  const context = { fillStyle: "", fillRect: vi.fn(), drawImage: vi.fn() };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(context as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(function (
    this: HTMLCanvasElement,
    callback: BlobCallback,
    type = "",
  ) {
    drawn.push({ width: this.width, height: this.height, type, fill: context.fillStyle });
    callback(new Blob([new Uint8Array(sizes[type] ?? 10)], { type }));
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function decodes(width: number, height: number) {
  const bitmap = { width, height, close: vi.fn() };
  const decoder = vi.fn(async () => bitmap);
  vi.stubGlobal("createImageBitmap", decoder);
  return { bitmap, decoder };
}

describe("attachmentKind", () => {
  it.each([
    ["a.png", "image/png", "image"],
    ["a.JPG", "image/jpeg", "image"],
    ["a.webp", "image/webp", "image"],
    ["IMG.HEIC", "", "image"],
    ["notes.txt", "text/plain", "document"],
    ["README.MD", "", "document"],
    ["README.md", "application/octet-stream", "document"],
    ["a.pdf", "application/pdf", null],
    ["a.pdf", "image/png", null],
    ["a.svg", "image/svg+xml", null],
    ["a.gif", "image/gif", null],
    ["a.docx", "", null],
    ["noextension", "", null],
    ["constructor", "", null],
    ["x.constructor", "", null],
  ])("%s (%s) -> %s", (name, type, kind) => {
    expect(attachmentKind(new File(["x"], name, { type }), false)).toBe(kind);
  });

  it("takes PDF only where the server reads it", () => {
    expect(acceptedFiles(false)).not.toMatch(/pdf/i);
    expect(acceptedFiles(true)).toContain(".pdf,application/pdf");
    expect(attachmentKind(new File(["x"], "A.PDF"), true)).toBe("document");
    expect(attachmentKind(new File(["x"], "a.docx"), true)).toBeNull();
  });
});

describe("prepareUpload", () => {
  it.each([
    ["notes.md", "", "text/markdown"],
    ["notes.md", "application/octet-stream", "text/markdown"],
    ["NOTES.MD", "text/plain", "text/markdown"],
    ["notes.txt", "", "text/plain"],
    ["Fatura.PDF", "", "application/pdf"],
  ])("gives %s (%j) the type %s", async (name, type, expected) => {
    const file = await prepareUpload(new File(["metin"], name, { type }), "document", DEFAULT_LIMITS);
    expect([file.name, file.type, file.size]).toEqual([name, expected, 5]);
  });

  it("refuses a text file over the limit before uploading it", async () => {
    const limits = { ...DEFAULT_LIMITS, text_max_bytes: 4 };
    await expect(
      prepareUpload(new File(["12345"], "a.txt"), "document", limits),
    ).rejects.toBeInstanceOf(FileTooLargeError);
  });

  it("holds a PDF to its own limit, not to the text one", async () => {
    const limits = { ...DEFAULT_LIMITS, text_max_bytes: 4, pdf_max_bytes: 6 };
    const pdf = (content: string) => prepareUpload(new File([content], "a.pdf"), "document", limits);
    expect((await pdf("123456")).size).toBe(6);
    await expect(pdf("1234567")).rejects.toBeInstanceOf(FileTooLargeError);
  });

  it("refuses an enormous picture before decoding it", async () => {
    const { decoder } = decodes(100, 100);
    const source = new File(["x"], "a.png", { type: "image/png" });
    Object.defineProperty(source, "size", { value: MAX_SOURCE_BYTES + 1 });
    await expect(prepareUpload(source, "image", DEFAULT_LIMITS)).rejects.toBeInstanceOf(
      FileTooLargeError,
    );
    expect(decoder).not.toHaveBeenCalled();
  });

  it("lowers the JPEG quality until the picture fits", async () => {
    decodes(2000, 2000);
    const tried: (number | undefined)[] = [];
    vi.mocked(HTMLCanvasElement.prototype.toBlob).mockImplementation((callback, type, quality) => {
      tried.push(quality);
      callback(new Blob([new Uint8Array(Math.round((quality ?? 1) * 100))], { type }));
    });
    const limits = { ...DEFAULT_LIMITS, image_max_bytes: 70 };
    const source = new File(["x"], "a.jpg", { type: "image/jpeg" });
    expect((await prepareUpload(source, "image", limits)).size).toBe(65);
    expect(tried).toEqual([0.9, 0.8, 0.65]);
  });

  it("redraws a picture upright at no more than 2048 px, on white", async () => {
    const { bitmap, decoder } = decodes(4096, 1024);
    const source = new File(["x"], "IMG.final.jpeg", { type: "image/jpeg" });
    const file = await prepareUpload(source, "image", DEFAULT_LIMITS);
    expect(decoder).toHaveBeenCalledWith(source, { imageOrientation: "from-image" });
    expect(drawn).toEqual([
      { width: MAX_LONG_SIDE, height: 512, type: "image/jpeg", fill: "#ffffff" },
    ]);
    expect([file.name, file.type]).toEqual(["IMG.final.jpg", "image/jpeg"]);
    expect(bitmap.close).toHaveBeenCalled();
  });

  it("keeps a small PNG a PNG at its own size", async () => {
    decodes(300, 200);
    const file = await prepareUpload(
      new File(["x"], "image.png", { type: "image/png" }),
      "image",
      DEFAULT_LIMITS,
    );
    expect(drawn).toMatchObject([{ width: 300, height: 200, type: "image/png" }]);
    expect([file.name, file.type]).toEqual(["image.png", "image/png"]);
  });

  it("turns a PNG over the limit into a JPEG whose name agrees, and refuses one still over it", async () => {
    decodes(2000, 2000);
    const limits = { ...DEFAULT_LIMITS, image_max_bytes: 100 };
    const source = new File(["x"], "ekran.png", { type: "image/png" });
    sizes = { "image/png": 101, "image/jpeg": 100 };
    const file = await prepareUpload(source, "image", limits);
    expect([file.name, file.type]).toEqual(["ekran.jpg", "image/jpeg"]);
    sizes = { "image/png": 101, "image/jpeg": 101 };
    await expect(prepareUpload(source, "image", limits)).rejects.toBeInstanceOf(FileTooLargeError);
  });

  it("refuses a picture the browser cannot decode (HEIC)", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn().mockRejectedValue(new DOMException("no")));
    await expect(
      prepareUpload(new File(["x"], "IMG.HEIC", { type: "image/heic" }), "image", DEFAULT_LIMITS),
    ).rejects.toBeInstanceOf(UndecodablePictureError);
    expect(drawn).toEqual([]);
  });
});

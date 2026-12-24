"use client";

/**
 * Phase 7b D12 (ADR-027 decision 7): the browser-side re-encoder for a
 * picture the owner attaches on `/workshop`. The ONE file of the Workshop
 * tree the drill lets decode and draw pixels, with exactly three forms:
 * `createImageBitmap(`, `getContext("2d")` and `.toBlob(` -- nothing else
 * from the drill's list (no data URLs, no object URLs, no blob constructor).
 *
 * Why: the picture is decoded with the browser's own sandboxed decoder,
 * turned upright (EXIF orientation applied), scaled to a long side of at
 * most 2048 px and re-encoded (JPEG 0.9, or PNG for a PNG source) -- which
 * also drops every metadata block before anything leaves the browser. The
 * result is only ever a request body (`FormData.append`) to Friday's own
 * BFF, which re-validates and sanitises it; it is never assigned to a DOM
 * property. HEIC and anything else the browser cannot decode is refused
 * with `UndecodableImageError` and nothing is uploaded.
 */

export const MAX_LONG_SIDE = 2048;
export const JPEG_QUALITY = 0.9;
/**
 * The backend's default `AI_VISION_MAX_BYTES` (4 MiB): a PNG re-encode
 * larger than this is redone as JPEG (which is far smaller) rather than
 * refused by the backend. Tracks `MAX_REFERENCE_UPLOAD_BYTES` in `bff.ts`.
 */
export const MAX_ENCODED_BYTES = 4 * 1024 * 1024;
/** What a transparent area becomes (pictures are flattened before encoding). */
export const BACKGROUND = "#ffffff";
/** Decodable by the page (no HEIC: browsers cannot decode it here). */
export const ACCEPTED_TYPES = "image/png,image/jpeg,image/webp";

export type EncodedType = "image/png" | "image/jpeg";

export interface EncodedImage {
  blob: Blob;
  type: EncodedType;
  width: number;
  height: number;
}

export class UndecodableImageError extends Error {
  constructor() {
    super("undecodable image");
    this.name = "UndecodableImageError";
  }
}

/** The drawn size: the same aspect, the long side at most `max`, at least 1 px. */
export function scaledSize(width: number, height: number, max = MAX_LONG_SIDE): { width: number; height: number } {
  const long = Math.max(width, height);
  if (!(long > 0)) throw new UndecodableImageError();
  const scale = long > max ? max / long : 1;
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

/**
 * Encode a drawn canvas as `type` (JPEG at 0.9). With `background`, the
 * canvas is first composited onto that solid colour (a transparent stage
 * snapshot, branch 5) -- on a second canvas, never by reading pixels back.
 */
export function encodeCanvas(
  canvas: HTMLCanvasElement,
  { type = "image/jpeg", background }: { type?: EncodedType; background?: string } = {},
): Promise<Blob> {
  let source = canvas;
  if (background) {
    source = document.createElement("canvas");
    source.width = canvas.width;
    source.height = canvas.height;
    const context = source.getContext("2d");
    if (!context) return Promise.reject(new UndecodableImageError());
    context.fillStyle = background;
    context.fillRect(0, 0, source.width, source.height);
    context.drawImage(canvas, 0, 0);
  }
  return new Promise((resolve, reject) => {
    source.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new UndecodableImageError())),
      type,
      type === "image/jpeg" ? JPEG_QUALITY : undefined,
    );
  });
}

/**
 * Decode `file` upright, scale it to a long side ≤ 2048 and re-encode it:
 * PNG for a PNG source, otherwise JPEG. Every picture is flattened onto a
 * solid white background first (transparency would otherwise turn black in
 * a JPEG and means nothing to a vision model in a PNG), and a PNG larger
 * than `MAX_ENCODED_BYTES` is redone as JPEG from the same canvas.
 */
export async function encodeImage(file: Blob): Promise<EncodedImage> {
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    throw new UndecodableImageError();
  }
  try {
    const { width, height } = scaledSize(bitmap.width, bitmap.height);
    let type: EncodedType = file.type === "image/png" ? "image/png" : "image/jpeg";
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) throw new UndecodableImageError();
    context.fillStyle = BACKGROUND;
    context.fillRect(0, 0, width, height);
    context.drawImage(bitmap, 0, 0, width, height);
    let blob = await encodeCanvas(canvas, { type });
    if (type === "image/png" && blob.size > MAX_ENCODED_BYTES) {
      type = "image/jpeg";
      blob = await encodeCanvas(canvas, { type });
    }
    return { blob, type, width, height };
  } finally {
    bitmap.close();
  }
}

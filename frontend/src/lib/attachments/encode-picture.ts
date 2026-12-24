"use client";

/**
 * Phase 22 D15: a picture is redrawn in the browser before upload -- upright,
 * its long side at most 2 048 px, without its metadata. The result only ever
 * becomes a request body; previews come from the BFF picture route.
 *
 * This repeats part of Workshop's encoder on purpose: the Workshop drill, a
 * security test, lets only two named Workshop files import that one.
 */

export const MAX_LONG_SIDE = 2048;
/** Larger files are refused unread: decoding one could exhaust the tab. A
 *  phone photo is at most about 25 MB. */
export const MAX_SOURCE_BYTES = 50 * 1024 * 1024;
/** Tried in this order until the result fits. */
const JPEG_QUALITIES = [0.9, 0.8, 0.65, 0.5];

export type PictureType = "image/png" | "image/jpeg";

/** The browser cannot decode the file (HEIC in most of them, a broken file). */
export class UndecodablePictureError extends Error {
  constructor() {
    super("undecodable picture");
    this.name = "UndecodablePictureError";
  }
}

function toBlob(canvas: HTMLCanvasElement, type: PictureType, quality?: number): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new UndecodablePictureError())),
      type,
      quality,
    );
  });
}

/**
 * PNG stays PNG, everything else becomes JPEG; so does a PNG that would be
 * larger than `maxBytes`. A JPEG that is larger is tried again at lower
 * qualities; the last try is returned whatever its size. Drawn on white,
 * because transparency would turn black in a JPEG.
 */
export async function encodePicture(
  file: Blob,
  maxBytes: number,
): Promise<{ blob: Blob; type: PictureType }> {
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    throw new UndecodablePictureError();
  }
  try {
    const scale = Math.min(1, MAX_LONG_SIDE / Math.max(bitmap.width, bitmap.height, 1));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new UndecodablePictureError();
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    if (file.type === "image/png") {
      const blob = await toBlob(canvas, "image/png");
      if (blob.size <= maxBytes) return { blob, type: "image/png" };
    }
    let blob: Blob | null = null;
    for (const quality of JPEG_QUALITIES) {
      blob = await toBlob(canvas, "image/jpeg", quality);
      if (blob.size <= maxBytes) break;
    }
    return { blob: blob!, type: "image/jpeg" };
  } finally {
    bitmap.close();
  }
}

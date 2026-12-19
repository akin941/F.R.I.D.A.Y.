import { MAX_SOURCE_BYTES, encodePicture } from "@/lib/attachments/encode-picture";
import type { ApiAttachmentLimits, AttachmentKind } from "@/types/api";

/**
 * Which files the composer takes, and what it uploads for them (Phase 22
 * D15). The backend wants the extension and the MIME type to agree, and
 * browsers often give a `.md` file no type at all, so the type is set here
 * from the extension. PDF only when the server says it reads them
 * (`pdf_enabled`).
 */

/** The file dialog's `accept` list. */
export function acceptedFiles(pdfEnabled: boolean): string {
  const types = ".png,.jpg,.jpeg,.txt,.md,image/png,image/jpeg,text/plain,text/markdown";
  return pdfEnabled ? `${types},.pdf,application/pdf` : types;
}

/** The backend's defaults, used until `GET /status` has answered. */
export const DEFAULT_LIMITS = {
  image_max_bytes: 4 * 1024 * 1024,
  text_max_bytes: 1_000_000,
  pdf_max_bytes: 10 * 1024 * 1024,
  per_message: 4,
  images_per_message: 4,
} satisfies Partial<ApiAttachmentLimits>;

export type UploadLimits = Pick<ApiAttachmentLimits, keyof typeof DEFAULT_LIMITS>;

const TEXT_TYPES: Record<string, string> = { txt: "text/plain", md: "text/markdown" };
// Never stored as they are: a picture is redrawn as PNG or JPEG first, and
// one this browser cannot decode gets a fixed message.
const PICTURE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"];
const PICTURE_EXTENSIONS = ["png", "jpg", "jpeg", "webp", "heic", "heif"];

export class FileTooLargeError extends Error {
  constructor() {
    super("file too large");
    this.name = "FileTooLargeError";
  }
}

function splitName(name: string): { base: string; extension: string } {
  const dot = name.lastIndexOf(".");
  return dot < 0
    ? { base: name, extension: "" }
    : { base: name.slice(0, dot), extension: name.slice(dot + 1).toLowerCase() };
}

/** What `file` would be attached as; null for a type Friday does not take. */
export function attachmentKind(file: File, pdfEnabled: boolean): AttachmentKind | null {
  const { extension } = splitName(file.name);
  if (extension === "pdf") return pdfEnabled ? "document" : null;
  if (Object.hasOwn(TEXT_TYPES, extension)) return "document";
  if (PICTURE_TYPES.includes(file.type)) return "image";
  return !file.type && PICTURE_EXTENSIONS.includes(extension) ? "image" : null;
}

/** The file to upload: a redrawn picture, or the document with its MIME type. */
export async function prepareUpload(
  file: File,
  kind: AttachmentKind,
  limits: UploadLimits,
): Promise<File> {
  const { base, extension } = splitName(file.name);
  if (kind === "document") {
    const pdf = extension === "pdf";
    if (file.size > (pdf ? limits.pdf_max_bytes : limits.text_max_bytes)) {
      throw new FileTooLargeError();
    }
    return new File([file], file.name, { type: pdf ? "application/pdf" : TEXT_TYPES[extension] });
  }
  if (file.size > MAX_SOURCE_BYTES) throw new FileTooLargeError();
  const { blob, type } = await encodePicture(file, limits.image_max_bytes);
  if (blob.size > limits.image_max_bytes) throw new FileTooLargeError();
  return new File([blob], `${base || "image"}.${type === "image/png" ? "png" : "jpg"}`, { type });
}

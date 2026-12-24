import "server-only";
import { NextResponse } from "next/server";
import { getAccessToken } from "@/lib/auth-cookies";
import { backendFetch } from "@/lib/backend-fetch";

/**
 * The upload side of the attachment BFF routes (Phase 22 D15). The backend
 * checks and cleans every file; this only bounds what is buffered here.
 */

/**
 * The boot ceilings of the backend's limits: `ATTACHMENT_PDF_MAX_BYTES` for a
 * PDF; for the rest the larger of `AI_VISION_MAX_BYTES` (a picture) and
 * `ATTACHMENT_TEXT_MAX_BYTES` (≤ 5 000 000). Ceilings, not defaults, so an
 * owner who raises a limit is not refused here first; the backend enforces
 * the configured value of each kind.
 */
export const MAX_PDF_BYTES = 20 * 1024 * 1024;
export const MAX_OTHER_BYTES = 5 * 1024 * 1024;
/** One request: the largest file and the backend's own 64 KiB of framing. */
export const MAX_ATTACHMENT_UPLOAD_BYTES = MAX_PDF_BYTES + 64 * 1024;

function refusal(status: number, detail: string, code?: string) {
  return NextResponse.json({ detail, ...(code ? { code } : {}) }, { status });
}

const tooLarge = () => refusal(413, "The file is too large.", "attachment_too_large");

/** The body, counted as it arrives; null once it passes `max` bytes. */
async function readAtMost(request: Request, max: number): Promise<Uint8Array<ArrayBuffer> | null> {
  const chunks: Uint8Array[] = [];
  let received = 0;
  const reader = request.body?.getReader();
  while (reader) {
    const { done, value } = await reader.read();
    if (done) break;
    received += value.byteLength;
    if (received > max) {
      await reader.cancel().catch(() => undefined);
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

/**
 * `POST attachments`: exactly one `file` part, rebuilt into a new form, so
 * nothing else of the browser's body travels on. The form is complete in
 * memory, so `fetch` sends a Content-Length: the backend refuses a chunked
 * upload (a test sends one to a real server).
 */
export async function proxyAttachmentUpload(request: Request, backendPath: string) {
  const accessToken = await getAccessToken();
  if (!accessToken) return refusal(401, "Not authenticated.");
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > MAX_ATTACHMENT_UPLOAD_BYTES) return tooLarge();
  const body = await readAtMost(request, MAX_ATTACHMENT_UPLOAD_BYTES);
  if (body === null) return tooLarge();

  let parts: [string, FormDataEntryValue][];
  try {
    const form = await new Response(body, {
      headers: { "Content-Type": request.headers.get("content-type") ?? "" },
    }).formData();
    parts = [...form.entries()];
  } catch {
    return refusal(400, "Invalid multipart body.");
  }
  const [name, file] = parts[0] ?? [];
  if (parts.length !== 1 || name !== "file" || typeof file !== "object") {
    return refusal(400, "Send exactly one `file` part.");
  }
  // The type is known only now; the backend wants name and type to agree.
  const pdf = /\.pdf$/i.test(file.name);
  if (file.size > (pdf ? MAX_PDF_BYTES : MAX_OTHER_BYTES)) return tooLarge();
  const upload = new FormData();
  upload.append("file", file, file.name);

  const upstream = await backendFetch(backendPath, {
    method: "POST",
    accessToken,
    body: upload,
    signal: request.signal,
  });
  const answer = await upstream.json().catch(() => ({}));
  return NextResponse.json(answer, {
    status: upstream.status,
    headers: { "Cache-Control": "no-store" },
  });
}

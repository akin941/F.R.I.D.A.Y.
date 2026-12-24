import "server-only";
import { NextResponse } from "next/server";
import { getAccessToken } from "@/lib/auth-cookies";
import { backendFetch } from "@/lib/backend-fetch";
import { sniffImageType } from "@/lib/image-signature";
import { isValidUuid } from "@/lib/uuid";

/**
 * Shared plumbing for the Workshop BFF routes (Phase 7 brief D7, D12):
 * every segment is validated before it reaches a backend path, the bearer
 * token stays server-side, and the backend's status and body are forwarded
 * (authorization stays in the backend). The mesh and the two downloads
 * pass the backend's bytes through unchanged, never parsed into HTML.
 */

const NOT_FOUND = () => NextResponse.json({ detail: "Not found." }, { status: 404 });
const NOT_AUTHENTICATED = () => NextResponse.json({ detail: "Not authenticated." }, { status: 401 });

/** A version number as the backend routes it (`<int:number>`, 1..). */
export function isVersionNumber(value: string): boolean {
  return /^[1-9][0-9]{0,5}$/.test(value);
}

export function validBuildVersion(buildId: string, number: string): boolean {
  return isValidUuid(buildId) && isVersionNumber(number);
}

/** The optional `?workspace=<uuid>` suffix: "" when absent, null when malformed. */
export function optionalWorkspace(searchParams: URLSearchParams): string | null {
  const workspace = searchParams.get("workspace");
  if (!workspace) return "";
  return isValidUuid(workspace) ? `?workspace=${workspace}` : null;
}

async function upstreamError(upstream: Response) {
  const body = await upstream.json().catch(() => ({}));
  return NextResponse.json(body, { status: upstream.status });
}

/**
 * `GET …/versions/<n>/mesh`: the backend's JSON passed through as text
 * (no re-serialisation of a multi-megabyte body), with its immutable
 * `Cache-Control` (versions never change). Anything but JSON is a 502.
 */
export async function proxyMesh(backendPath: string) {
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const upstream = await backendFetch(backendPath, { accessToken });
  if (!upstream.ok) return upstreamError(upstream);
  const type = (upstream.headers.get("content-type") ?? "").split(";")[0]!.trim().toLowerCase();
  if (type !== "application/json") {
    await upstream.body?.cancel().catch(() => undefined);
    return NextResponse.json({ detail: "Unexpected mesh body." }, { status: 502 });
  }
  return new Response(await upstream.text(), {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": upstream.headers.get("cache-control") ?? "private, no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

const DOWNLOADS = {
  stl: { type: "model/stl", disposition: /^attachment; filename="workshop-[0-9a-f]{8}-v[1-9][0-9]{0,5}\.stl"$/ },
  json: {
    type: "application/json",
    disposition: /^attachment; filename="workshop-[0-9a-f]{8}-v[1-9][0-9]{0,5}\.json"$/,
  },
} as const;

/**
 * `GET …/versions/<n>/export.(stl|json)`: streamed through with the
 * backend's own headers, provided they are the expected ones -- the
 * declared type and an `attachment` whose filename is the fixed
 * `workshop-<id prefix>-v<n>.<ext>` pattern (never the title, brief D7).
 * Otherwise a 502: nothing else is ever served from these URLs. The page
 * links here with a plain `<a download>`; no Blob is built anywhere (D9).
 */
export async function proxyDownload(backendPath: string, format: keyof typeof DOWNLOADS) {
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const expected = DOWNLOADS[format];
  // JSON is listed too: the backend views negotiate with their JSON renderer
  // (an error body), then answer with the file itself.
  const upstream = await backendFetch(backendPath, {
    accessToken,
    accept: `${expected.type}, application/json;q=0.9`,
  });
  if (!upstream.ok) return upstreamError(upstream);
  const type = (upstream.headers.get("content-type") ?? "").split(";")[0]!.trim().toLowerCase();
  const disposition = upstream.headers.get("content-disposition") ?? "";
  if (type !== expected.type || !expected.disposition.test(disposition) || !upstream.body) {
    await upstream.body?.cancel().catch(() => undefined);
    return NextResponse.json({ detail: "Unexpected download." }, { status: 502 });
  }
  const headers: Record<string, string> = {
    "Content-Type": upstream.headers.get("content-type") ?? expected.type,
    "Content-Disposition": disposition,
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
  };
  const length = upstream.headers.get("content-length");
  if (length && /^[0-9]+$/.test(length)) headers["Content-Length"] = length;
  return new Response(upstream.body, { status: 200, headers });
}

// --- Phase 7b D8/D13: the pictures ("Görsel ekle") ---------------------------

/**
 * The backend's `AI_VISION_MAX_BYTES` boot ceiling (5 MiB, the top of its
 * range in `config/settings/base.py`) plus 64 KiB of multipart framing. This
 * MUST track `AI_VISION_MAX_BYTES`: it is the ceiling, not the 4 MiB
 * default, so an owner who raises the setting is not refused here first;
 * the backend enforces the configured value exactly (413
 * `workshop_reference_too_large`). Change both together, along with
 * `MAX_ENCODED_BYTES` in `encode-image.ts`.
 */
export const MAX_REFERENCE_UPLOAD_BYTES = 5 * 1024 * 1024 + 64 * 1024;
/** One stored picture is at most `AI_VISION_MAX_BYTES` (4 MiB; 5 MiB is the boot ceiling). */
export const MAX_REFERENCE_IMAGE_BYTES = 5 * 1024 * 1024;
const REFERENCE_TYPES = ["image/png", "image/jpeg"] as const;

function referenceTooLarge() {
  return NextResponse.json(
    { detail: "The picture is too large.", code: "workshop_reference_too_large" },
    { status: 413 },
  );
}

/**
 * `POST references`: the multipart body streamed through with the same cap
 * as the backend's own guard (≤ `MAX_REFERENCE_UPLOAD_BYTES`, 413 above it),
 * counted off a clone before `formData()` buffers it (a chunked request has
 * no trustworthy Content-Length; the voice upload route's pattern). The
 * backend re-validates and sanitises everything regardless.
 */
export async function proxyReferenceUpload(request: Request, backendPath: string) {
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > MAX_REFERENCE_UPLOAD_BYTES) return referenceTooLarge();
  const reader = request.clone().body?.getReader();
  if (reader) {
    let received = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      received += value.byteLength;
      if (received > MAX_REFERENCE_UPLOAD_BYTES) {
        await reader.cancel();
        return referenceTooLarge();
      }
    }
  }
  let formData: FormData;
  try {
    formData = await request.formData();
  } catch {
    return NextResponse.json({ detail: "Invalid multipart body." }, { status: 400 });
  }
  const upstream = await backendFetch(backendPath, {
    method: "POST",
    accessToken,
    body: formData,
    signal: request.signal,
  });
  const body = await upstream.json().catch(() => ({}));
  return NextResponse.json(body, { status: upstream.status, headers: { "Cache-Control": "no-store" } });
}

/**
 * `GET references/<id>/image`: the stored picture, provided the upstream
 * type is PNG or JPEG and matches the bytes' own signature within the cap
 * -- anything else is a 502, never passed on as an image. Served with the
 * media headers (`nosniff`, `default-src 'none'; sandbox`, no cache).
 */
export async function proxyReferenceImage(backendPath: string) {
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const upstream = await backendFetch(backendPath, { accessToken, accept: REFERENCE_TYPES.join(", ") });
  const declared = (upstream.headers.get("content-type") ?? "").split(";")[0]!.trim().toLowerCase();
  if (!upstream.ok || !(REFERENCE_TYPES as readonly string[]).includes(declared)) {
    if (!upstream.ok) return upstreamError(upstream);
    await upstream.body?.cancel().catch(() => undefined);
    return NextResponse.json({ detail: "Not an image." }, { status: 502 });
  }
  if (Number(upstream.headers.get("content-length") ?? "0") > MAX_REFERENCE_IMAGE_BYTES) {
    await upstream.body?.cancel().catch(() => undefined);
    return NextResponse.json({ detail: "Not an image." }, { status: 502 });
  }
  const bytes = new Uint8Array(await upstream.arrayBuffer());
  if (bytes.length > MAX_REFERENCE_IMAGE_BYTES || sniffImageType(bytes) !== declared) {
    return NextResponse.json({ detail: "Not an image." }, { status: 502 });
  }
  const extension = declared === "image/png" ? "png" : "jpg";
  return new Response(bytes, {
    status: 200,
    headers: {
      "Content-Type": declared,
      "Content-Length": String(bytes.length),
      "Content-Disposition": `inline; filename="reference.${extension}"`,
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; sandbox",
    },
  });
}

export { NOT_FOUND as notFound };

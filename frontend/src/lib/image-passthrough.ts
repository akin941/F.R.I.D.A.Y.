import { NextResponse } from "next/server";
import { getAccessToken } from "@/lib/auth-cookies";
import { backendFetch } from "@/lib/backend-fetch";
import { type ImageType, sniffImageType } from "@/lib/image-signature";

/**
 * The BFF side of an owner-only image (Phase 19 D7; reference pictures,
 * Phase 7b D10). Authorization stays in the backend; here the upstream
 * content type must be one of `types` and match the bytes' own signature,
 * within `maxBytes` -- anything else is a 502, never passed on as an image.
 * The response is uncached, unsniffable and sandboxed.
 */

/** Reference pictures are PNG/JPEG only (`ai_core.images.inspect_input`). */
export const REFERENCE_TYPES = ["image/png", "image/jpeg"] as const satisfies readonly ImageType[];

/** The upper boot bound of `AI_VISION_MAX_BYTES` (5 MiB). */
export const MAX_REFERENCE_BYTES = 5_242_880;

const NOT_AN_IMAGE = () => NextResponse.json({ detail: "Not an image." }, { status: 502 });

export async function passImageThrough(
  backendPath: string,
  { types, maxBytes }: { types: readonly ImageType[]; maxBytes: number },
): Promise<Response> {
  const accessToken = await getAccessToken();
  if (!accessToken) return NextResponse.json({ detail: "Not authenticated." }, { status: 401 });
  const upstream = await backendFetch(backendPath, { accessToken, accept: types.join(", ") });
  const declared = (upstream.headers.get("content-type") ?? "").split(";")[0]!.trim().toLowerCase();
  const allowed = (types as readonly string[]).includes(declared);
  if (!upstream.ok || !allowed) {
    const body = await upstream.json().catch(() => ({}));
    return NextResponse.json(body, { status: upstream.ok ? 502 : upstream.status });
  }
  if (Number(upstream.headers.get("content-length") ?? "0") > maxBytes) {
    await upstream.body?.cancel().catch(() => undefined);
    return NOT_AN_IMAGE();
  }
  const bytes = new Uint8Array(await upstream.arrayBuffer());
  if (bytes.length > maxBytes || sniffImageType(bytes) !== declared) return NOT_AN_IMAGE();
  return new Response(bytes, {
    status: 200,
    headers: {
      "Content-Type": declared,
      "Content-Length": String(bytes.length),
      "Content-Disposition": "inline",
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; sandbox",
    },
  });
}

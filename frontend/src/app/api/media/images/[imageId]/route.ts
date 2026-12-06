import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { getAccessToken } from "@/lib/auth-cookies";
import { backendFetch } from "@/lib/backend-fetch";
import { notFound, validSegments } from "@/lib/bff-proxy";
import { IMAGE_TYPES, MAX_IMAGE_BYTES, isImageType, sniffImageType } from "@/lib/image-signature";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ imageId: string }>;
}

const NOT_AN_IMAGE = () => NextResponse.json({ detail: "Not an image." }, { status: 502 });

/**
 * `GET /api/media/images/<id>` (Phase 19 D7): one generated image, owner
 * only (authorization stays in the backend). The upstream content type
 * must be PNG/JPEG/WebP and match the bytes' own signature, within the
 * 8 MB cap; anything else is a 502, never passed on as an image.
 */
export async function GET(_request: NextRequest, { params }: RouteParams) {
  const { imageId } = await params;
  if (!validSegments([imageId])) return notFound();
  const accessToken = await getAccessToken();
  if (!accessToken) return NextResponse.json({ detail: "Not authenticated." }, { status: 401 });
  const upstream = await backendFetch(`/media/images/${imageId}`, {
    accessToken,
    accept: IMAGE_TYPES.join(", "),
  });
  const declared = (upstream.headers.get("content-type") ?? "").split(";")[0]!.trim().toLowerCase();
  if (!upstream.ok || !isImageType(declared)) {
    const body = await upstream.json().catch(() => ({}));
    return NextResponse.json(body, { status: upstream.ok ? 502 : upstream.status });
  }
  if (Number(upstream.headers.get("content-length") ?? "0") > MAX_IMAGE_BYTES) {
    await upstream.body?.cancel().catch(() => undefined);
    return NOT_AN_IMAGE();
  }
  const bytes = new Uint8Array(await upstream.arrayBuffer());
  if (bytes.length > MAX_IMAGE_BYTES || sniffImageType(bytes) !== declared) return NOT_AN_IMAGE();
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

import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { getAccessToken } from "@/lib/auth-cookies";
import { backendFetch } from "@/lib/backend-fetch";
import { notFound, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ captureId: string }>;
}

const MAX_BYTES = 2_097_152;

/**
 * `GET /api/connectors/browser/captures/<id>` (Phase 17 D4): one screenshot
 * `browser_screenshot` took, as the backend's checked `image/png` (own
 * workspace only -- authorization stays in the backend). Anything that is
 * not a PNG within the cap is never passed on as an image.
 */
export async function GET(_request: NextRequest, { params }: RouteParams) {
  const { captureId } = await params;
  if (!validSegments([captureId])) return notFound();
  const accessToken = await getAccessToken();
  if (!accessToken) return NextResponse.json({ detail: "Not authenticated." }, { status: 401 });
  const upstream = await backendFetch(`/connectors/browser/captures/${captureId}`, {
    accessToken,
    accept: "image/png",
  });
  const contentType = upstream.headers.get("content-type") ?? "";
  if (!upstream.ok || !contentType.startsWith("image/png")) {
    const body = await upstream.json().catch(() => ({}));
    return NextResponse.json(body, { status: upstream.ok ? 502 : upstream.status });
  }
  const bytes = new Uint8Array(await upstream.arrayBuffer());
  const signature = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
  if (bytes.length > MAX_BYTES || !signature.every((b, i) => bytes[i] === b)) {
    return NextResponse.json({ detail: "Not an image." }, { status: 502 });
  }
  return new Response(bytes, {
    status: 200,
    headers: {
      "Content-Type": "image/png",
      "Content-Length": String(bytes.length),
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; sandbox",
    },
  });
}

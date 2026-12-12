import type { NextRequest } from "next/server";
import { notFound, validSegments } from "@/lib/bff-proxy";
import { IMAGE_TYPES, MAX_IMAGE_BYTES } from "@/lib/image-signature";
import { passImageThrough } from "@/lib/image-passthrough";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ imageId: string }>;
}

/**
 * `GET /api/media/images/<id>` (Phase 19 D7): one generated image, owner
 * only (authorization stays in the backend). The upstream content type
 * must be PNG/JPEG/WebP and match the bytes' own signature, within the
 * 8 MB cap; anything else is a 502, never passed on as an image.
 */
export async function GET(_request: NextRequest, { params }: RouteParams) {
  const { imageId } = await params;
  if (!validSegments([imageId])) return notFound();
  return passImageThrough(`/media/images/${imageId}`, {
    types: IMAGE_TYPES,
    maxBytes: MAX_IMAGE_BYTES,
  });
}

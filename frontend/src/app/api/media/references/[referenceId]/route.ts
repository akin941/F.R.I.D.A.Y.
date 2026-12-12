import type { NextRequest } from "next/server";
import { notFound, validSegments } from "@/lib/bff-proxy";
import { MAX_REFERENCE_BYTES, REFERENCE_TYPES, passImageThrough } from "@/lib/image-passthrough";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ referenceId: string }>;
}

/**
 * `GET /api/media/references/<id>` (Phase 7b D10): the reference picture an
 * `image_generate` card carries, owner only (authorization stays in the
 * backend). PNG/JPEG only, matching the bytes' own signature, within the
 * 5 MiB reference cap; anything else is a 502. Read-only: there is no
 * upload or delete through this route.
 */
export async function GET(_request: NextRequest, { params }: RouteParams) {
  const { referenceId } = await params;
  if (!validSegments([referenceId])) return notFound();
  return passImageThrough(`/media/references/${referenceId}`, {
    types: REFERENCE_TYPES,
    maxBytes: MAX_REFERENCE_BYTES,
  });
}

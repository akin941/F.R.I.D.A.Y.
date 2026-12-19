import type { NextRequest } from "next/server";
import { notFound, workspaceSuffix } from "@/lib/bff-proxy";
import { MAX_REFERENCE_BYTES, REFERENCE_TYPES, passImageThrough } from "@/lib/image-passthrough";
import { isValidUuid } from "@/lib/uuid";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ attachmentId: string }>;
}

// Phase 22 D10: one attached picture -- PNG or JPEG by its own signature, at
// most `AI_VISION_MAX_BYTES`' ceiling, uncached and sandboxed.
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { attachmentId } = await params;
  if (!isValidUuid(attachmentId)) return notFound();
  const query = workspaceSuffix(request);
  if (typeof query !== "string") return query;
  return passImageThrough(`/attachments/${attachmentId}/image${query}`, {
    types: REFERENCE_TYPES,
    maxBytes: MAX_REFERENCE_BYTES,
  });
}

import type { NextRequest } from "next/server";
import { validSegments } from "@/lib/bff-proxy";
import { notFound, proxyReferenceImage } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ referenceId: string }>;
}

// Phase 7b D8/D12: one picture's bytes -- the only image source the page
// shows for a picture (`<img>` of this URL; never a data or object URL).
export async function GET(_request: NextRequest, { params }: RouteParams) {
  const { referenceId } = await params;
  if (!validSegments([referenceId])) return notFound();
  return proxyReferenceImage(`/workshop/references/${referenceId}/image`);
}

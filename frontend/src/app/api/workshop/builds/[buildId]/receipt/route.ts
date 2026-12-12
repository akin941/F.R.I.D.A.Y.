import type { NextRequest } from "next/server";
import { notFound, proxyGet, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string }>;
}

// Phase 7 D5/D7: the build's cost receipt, computed by the backend from ModelUsage only.
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { buildId } = await params;
  if (!validSegments([buildId])) return notFound();
  return proxyGet(request, `/workshop/builds/${buildId}/receipt`);
}

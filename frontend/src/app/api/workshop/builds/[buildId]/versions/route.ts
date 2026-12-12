import type { NextRequest } from "next/server";
import { notFound, proxyGet, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string }>;
}

// Phase 7 D7: the version list (never the specs).
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { buildId } = await params;
  if (!validSegments([buildId])) return notFound();
  return proxyGet(request, `/workshop/builds/${buildId}/versions`);
}

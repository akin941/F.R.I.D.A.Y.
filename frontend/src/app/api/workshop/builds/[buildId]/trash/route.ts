import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string }>;
}

// Phase 7 D7/D10: a reversible trash move (ADR-009); refused while a call is in flight. No body.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { buildId } = await params;
  if (!validSegments([buildId])) return notFound();
  return proxyMutation(request, "POST", `/workshop/builds/${buildId}/trash`, { withBody: false });
}

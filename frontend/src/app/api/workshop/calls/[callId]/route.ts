import type { NextRequest } from "next/server";
import { notFound, proxyGet, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ callId: string }>;
}

// Phase 7 D7: one call's status (polled by the page).
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { callId } = await params;
  if (!validSegments([callId])) return notFound();
  return proxyGet(request, `/workshop/calls/${callId}`);
}

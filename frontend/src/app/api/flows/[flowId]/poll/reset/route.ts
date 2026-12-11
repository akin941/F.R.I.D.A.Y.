import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ flowId: string }>;
}

// Phase 20 D5: forget a poll trigger's seen items (the next poll baselines).
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyMutation(request, "POST", `/flows/${flowId}/poll/reset`, { withBody: false });
}

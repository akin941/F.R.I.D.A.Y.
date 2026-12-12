import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string }>;
}

// Phase 7 D7/D10: back from the trash within TRASH_RETENTION_DAYS. No body.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { buildId } = await params;
  if (!validSegments([buildId])) return notFound();
  return proxyMutation(request, "POST", `/workshop/builds/${buildId}/restore`, { withBody: false });
}

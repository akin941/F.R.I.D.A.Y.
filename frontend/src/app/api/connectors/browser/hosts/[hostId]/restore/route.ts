import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ hostId: string }>;
}

// ADR-009: back from the trash.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { hostId } = await params;
  if (!validSegments([hostId])) return notFound();
  return proxyMutation(request, "POST", `/connectors/browser/hosts/${hostId}/restore`, {
    withBody: false,
  });
}

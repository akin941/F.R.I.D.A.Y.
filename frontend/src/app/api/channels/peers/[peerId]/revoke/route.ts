import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ peerId: string }>;
}

// The peer is silenced; its conversation stays (ADR-009).
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { peerId } = await params;
  if (!validSegments([peerId])) return notFound();
  return proxyMutation(request, "POST", `/channels/peers/${peerId}/revoke`, { withBody: false });
}

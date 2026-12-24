import type { NextRequest } from "next/server";
import { notFound, proxyDelete, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ hostId: string }>;
}

// ADR-009: to the trash (restorable).
export async function DELETE(request: NextRequest, { params }: RouteParams) {
  const { hostId } = await params;
  if (!validSegments([hostId])) return notFound();
  return proxyDelete(request, `/connectors/browser/hosts/${hostId}`);
}

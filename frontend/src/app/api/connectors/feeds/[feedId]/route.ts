import type { NextRequest } from "next/server";
import { notFound, proxyDelete, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ feedId: string }>;
}

// ADR-009: to the trash (restorable).
export async function DELETE(request: NextRequest, { params }: RouteParams) {
  const { feedId } = await params;
  if (!validSegments([feedId])) return notFound();
  return proxyDelete(request, `/connectors/feeds/${feedId}`);
}

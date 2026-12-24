import type { NextRequest } from "next/server";
import { notFound, proxyDelete, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ credentialId: string }>;
}

// ADR-009: to the trash (unusable at once, restorable).
export async function DELETE(request: NextRequest, { params }: RouteParams) {
  const { credentialId } = await params;
  if (!validSegments([credentialId])) return notFound();
  return proxyDelete(request, `/connectors/credentials/${credentialId}`);
}

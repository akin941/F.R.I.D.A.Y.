import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ credentialId: string }>;
}

// ADR-009: bring a trashed credential back.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { credentialId } = await params;
  if (!validSegments([credentialId])) return notFound();
  return proxyMutation(request, "POST", `/connectors/credentials/${credentialId}/restore`, {
    withBody: false,
  });
}

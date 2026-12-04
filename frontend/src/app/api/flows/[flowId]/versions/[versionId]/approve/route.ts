import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ flowId: string; versionId: string }>;
}

// Approve by the sha256 and allowlist hash the owner was shown.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { flowId, versionId } = await params;
  if (!validSegments([flowId, versionId])) return notFound();
  return proxyMutation(request, "POST", `/flows/${flowId}/versions/${versionId}/approve`);
}

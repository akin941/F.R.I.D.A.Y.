import type { NextRequest } from "next/server";
import { notFound, proxyGet, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ flowId: string; versionId: string }>;
}

// What the owner is shown before approving: allowlist, its hash, problems.
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { flowId, versionId } = await params;
  if (!validSegments([flowId, versionId])) return notFound();
  return proxyGet(request, `/flows/${flowId}/versions/${versionId}/review`);
}

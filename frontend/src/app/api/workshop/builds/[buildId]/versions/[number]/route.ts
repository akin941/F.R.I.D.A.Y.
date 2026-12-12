import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";
import { notFound, validBuildVersion } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string; number: string }>;
}

// Phase 7 D7: one version with its spec (JSON data; rendered as text only).
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { buildId, number } = await params;
  if (!validBuildVersion(buildId, number)) return notFound();
  return proxyGet(request, `/workshop/builds/${buildId}/versions/${number}`);
}

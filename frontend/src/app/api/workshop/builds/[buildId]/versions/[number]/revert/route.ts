import type { NextRequest } from "next/server";
import { proxyMutation } from "@/lib/bff-proxy";
import { notFound, validBuildVersion } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string; number: string }>;
}

// Phase 7 D7/D10: a new version copying <n> -- zero model calls. No body.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { buildId, number } = await params;
  if (!validBuildVersion(buildId, number)) return notFound();
  return proxyMutation(request, "POST", `/workshop/builds/${buildId}/versions/${number}/revert`, {
    withBody: false,
  });
}

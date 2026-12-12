import type { NextRequest } from "next/server";
import { notFound, proxyMesh, validBuildVersion } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string; number: string }>;
}

// Phase 7 D7/D11: the version's per-part meshes (base64 LE Float32/Uint32).
export async function GET(_request: NextRequest, { params }: RouteParams) {
  const { buildId, number } = await params;
  if (!validBuildVersion(buildId, number)) return notFound();
  return proxyMesh(`/workshop/builds/${buildId}/versions/${number}/mesh`);
}

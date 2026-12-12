import type { NextRequest } from "next/server";
import { notFound, proxyDownload, validBuildVersion } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string; number: string }>;
}

// Phase 7 D7/D11: the binary STL (world transforms baked), an attachment the page links to with a plain
// `<a download>` (brief D9: no blob is ever built in the page).
export async function GET(_request: NextRequest, { params }: RouteParams) {
  const { buildId, number } = await params;
  if (!validBuildVersion(buildId, number)) return notFound();
  return proxyDownload(`/workshop/builds/${buildId}/versions/${number}/export.stl`, "stl");
}

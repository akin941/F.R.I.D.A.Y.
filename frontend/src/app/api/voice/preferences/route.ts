import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyMutation } from "@/lib/bff-proxy";
import { isValidUuid } from "@/lib/uuid";

export const runtime = "nodejs";

/**
 * `PUT /api/voice/preferences` (Phase 19 D8): the owner picks (or clears)
 * the voice for one language. Owner, web session only on the backend; a
 * spoken utterance or a channel never reaches this route.
 */
export async function PUT(request: NextRequest) {
  const workspace = request.nextUrl.searchParams.get("workspace");
  if (workspace && !isValidUuid(workspace)) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  const suffix = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return proxyMutation(request, "PUT", `/voice/preferences${suffix}`);
}

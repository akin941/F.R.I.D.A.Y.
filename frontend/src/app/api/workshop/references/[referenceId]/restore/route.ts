import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";
import { optionalWorkspace } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ referenceId: string }>;
}

// Phase 7b D8/D13: bring a picture back from the trash (ADR-009; no body).
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { referenceId } = await params;
  if (!validSegments([referenceId])) return notFound();
  const query = optionalWorkspace(request.nextUrl.searchParams);
  if (query === null) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  return proxyMutation(request, "POST", `/workshop/references/${referenceId}/restore`, {
    withBody: false,
    query,
  });
}

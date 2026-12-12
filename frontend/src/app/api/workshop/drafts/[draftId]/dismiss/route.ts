import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";
import { optionalWorkspace } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ draftId: string }>;
}

// Phase 7b D4/D13: hide a live voice draft (confirm-class; no body; no
// model call).
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { draftId } = await params;
  if (!validSegments([draftId])) return notFound();
  const query = optionalWorkspace(request.nextUrl.searchParams);
  if (query === null) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  return proxyMutation(request, "POST", `/workshop/drafts/${draftId}/dismiss`, {
    withBody: false,
    query,
  });
}

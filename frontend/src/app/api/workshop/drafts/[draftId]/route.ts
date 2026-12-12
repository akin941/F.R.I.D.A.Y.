import type { NextRequest } from "next/server";
import { notFound, proxyGet, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ draftId: string }>;
}

// Phase 7b D4/D13: one live voice draft (the backend records the first
// open). A missing, expired, used, dismissed or foreign draft is a 404.
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { draftId } = await params;
  if (!validSegments([draftId])) return notFound();
  return proxyGet(request, `/workshop/drafts/${draftId}`, {
    optional: ["workspace"],
    uuids: ["workspace"],
  });
}

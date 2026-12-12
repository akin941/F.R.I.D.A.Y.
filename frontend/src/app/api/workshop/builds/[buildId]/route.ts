import type { NextRequest } from "next/server";
import { notFound, proxyGet, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string }>;
}

// Phase 7 D7: one build; PATCH carries `title`, `on_shelf`, `provider_class`
// (a confirm-class in-app write: the owner's click is the confirm).
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { buildId } = await params;
  if (!validSegments([buildId])) return notFound();
  return proxyGet(request, `/workshop/builds/${buildId}`);
}

export async function PATCH(request: NextRequest, { params }: RouteParams) {
  const { buildId } = await params;
  if (!validSegments([buildId])) return notFound();
  return proxyMutation(request, "PATCH", `/workshop/builds/${buildId}`);
}

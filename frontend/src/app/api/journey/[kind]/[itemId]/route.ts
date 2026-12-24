import type { NextRequest } from "next/server";
import { notFound, proxyGet, proxyMutation, validSegments } from "@/lib/bff-proxy";
import { isJourneyKind } from "@/lib/journey";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ kind: string; itemId: string }>;
}

// Phase 18 D7: one timeline item (+ a memory's content for the edit form).
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { kind, itemId } = await params;
  if (!isJourneyKind(kind) || !validSegments([itemId])) return notFound();
  return proxyGet(request, `/journey/${kind}/${itemId}`);
}

// An edit through the owning app's service (a fact edit is a new version).
export async function PATCH(request: NextRequest, { params }: RouteParams) {
  const { kind, itemId } = await params;
  if (!isJourneyKind(kind) || !validSegments([itemId])) return notFound();
  return proxyMutation(request, "PATCH", `/journey/${kind}/${itemId}`);
}

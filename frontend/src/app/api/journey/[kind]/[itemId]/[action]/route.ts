import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";
import { isJourneyAction, isJourneyKind } from "@/lib/journey";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ kind: string; itemId: string; action: string }>;
}

// Phase 18 D7: forget (archive / trash, reversible) or restore one item.
// There is no delete: permanent purge stays the gate-class trash view.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { kind, itemId, action } = await params;
  if (!isJourneyKind(kind) || !isJourneyAction(action) || !validSegments([itemId])) {
    return notFound();
  }
  return proxyMutation(request, "POST", `/journey/${kind}/${itemId}/${action}`, {
    withBody: false,
  });
}

import type { NextRequest } from "next/server";
import { notFound, proxyGet, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ intentId: string }>;
}

// Phase 18 D6/D7: one standing intent (the `/journey/<id>` page).
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { intentId } = await params;
  if (!validSegments([intentId])) return notFound();
  return proxyGet(request, `/intents/${intentId}`);
}

// Edit the label and/or the TTL (counted from now) of an active intent.
export async function PATCH(request: NextRequest, { params }: RouteParams) {
  const { intentId } = await params;
  if (!validSegments([intentId])) return notFound();
  return proxyMutation(request, "PATCH", `/intents/${intentId}`);
}

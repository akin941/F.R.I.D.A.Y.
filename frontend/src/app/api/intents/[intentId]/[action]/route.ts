import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

const ACTIONS: ReadonlySet<string> = new Set(["cancel", "restore"]);

interface RouteParams {
  params: Promise<{ intentId: string; action: string }>;
}

// Phase 18 D6/D7: cancel (= to the trash, reversible) or restore one intent.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { intentId, action } = await params;
  if (!ACTIONS.has(action) || !validSegments([intentId])) return notFound();
  return proxyMutation(request, "POST", `/intents/${intentId}/${action}`, { withBody: false });
}

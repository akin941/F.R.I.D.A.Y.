import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ kind: string; itemId: string; action: string }>;
}

// Per-item decisions on a learned proposal (D10); true = the action has a body.
// A memory proposal takes approve | edit (with optional curated fields) |
// reject, each with the `seen_updated_at` of the text on the screen; a fact
// takes approve | edit (the owner's version) | reject, and only edit has a
// body; a core-block proposal takes approve | reject only (no body). Anything
// else is a 404 before the backend is reached. The backend's list is in
// `memory/ingestion/digest.py`; `memory-routes.test.ts` compares the two.
const ACTIONS: Record<string, Record<string, boolean>> = {
  memory: { approve: true, edit: true, reject: true },
  fact: { approve: false, edit: true, reject: false },
  "core-block": { approve: false, reject: false },
};

export async function POST(request: NextRequest, { params }: RouteParams) {
  const { kind, itemId, action } = await params;
  const actions = Object.hasOwn(ACTIONS, kind) ? ACTIONS[kind] : undefined;
  if (!actions || !Object.hasOwn(actions, action) || !validSegments([itemId])) return notFound();
  return proxyMutation(
    request,
    "POST",
    `/memory/learning/proposals/${kind}/${itemId}/${action}`,
    { withBody: actions[action] },
  );
}

import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 19 D7: `keep` carries {"kept": bool}; `trash` (a reversible move,
// ADR-009) and `restore` carry no body. Permanent deletion is not here: it
// is the gated `purge_trash` approval (`image_ids`).
const ACTIONS: ReadonlyMap<string, boolean> = new Map([
  ["keep", true],
  ["trash", false],
  ["restore", false],
]);

interface RouteParams {
  params: Promise<{ imageId: string; action: string }>;
}

export async function POST(request: NextRequest, { params }: RouteParams) {
  const { imageId, action } = await params;
  const withBody = ACTIONS.get(action);
  if (withBody === undefined || !validSegments([imageId])) return notFound();
  return proxyMutation(request, "POST", `/media/images/${imageId}/${action}`, { withBody });
}

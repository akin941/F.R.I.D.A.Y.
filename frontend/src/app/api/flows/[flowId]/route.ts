import type { NextRequest } from "next/server";
import { notFound, proxyDelete, proxyGet, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ flowId: string }>;
}

export async function GET(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyGet(request, `/flows/${flowId}`);
}

// name, description, enabled, error_flow (Phase 20 D4).
export async function PATCH(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyMutation(request, "PATCH", `/flows/${flowId}`);
}

// ADR-009: move the flow to the trash (reversible; purged after retention).
export async function DELETE(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyDelete(request, `/flows/${flowId}`);
}

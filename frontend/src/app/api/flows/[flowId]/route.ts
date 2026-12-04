import type { NextRequest } from "next/server";
import { notFound, proxyGet, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ flowId: string }>;
}

export async function GET(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyGet(request, `/flows/${flowId}`);
}

// name, description, enabled.
export async function PATCH(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyMutation(request, "PATCH", `/flows/${flowId}`);
}

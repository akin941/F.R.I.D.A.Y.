import type { NextRequest } from "next/server";
import { notFound, proxyGet, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ flowId: string }>;
}

export async function GET(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyGet(request, `/flows/${flowId}/runs`);
}

// A manual run (`{"input": {...}}` optional); forwarded as a body-less 202.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyMutation(request, "POST", `/flows/${flowId}/runs`);
}

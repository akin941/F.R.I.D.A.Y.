import type { NextRequest } from "next/server";
import { notFound, proxyDelete, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ flowId: string }>;
}

// Rotate: the new secret is in this one response and never again.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyMutation(request, "POST", `/flows/${flowId}/webhook-secret`, { withBody: false });
}

export async function DELETE(request: NextRequest, { params }: RouteParams) {
  const { flowId } = await params;
  if (!validSegments([flowId])) return notFound();
  return proxyDelete(request, `/flows/${flowId}/webhook-secret`);
}

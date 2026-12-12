import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ requestId: string }>;
}

export async function POST(request: NextRequest, { params }: RouteParams) {
  const { requestId } = await params;
  if (!validSegments([requestId])) return notFound();
  return proxyMutation(request, "POST", `/channels/pairing/${requestId}/deny`, { withBody: false });
}

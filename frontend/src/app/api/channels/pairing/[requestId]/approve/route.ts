import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ requestId: string }>;
}

// `{"code"}`: the code the sender was shown (or the web shows, silent mode).
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { requestId } = await params;
  if (!validSegments([requestId])) return notFound();
  return proxyMutation(request, "POST", `/channels/pairing/${requestId}/approve`);
}

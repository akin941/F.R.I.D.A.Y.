import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ feedId: string }>;
}

export async function POST(request: NextRequest, { params }: RouteParams) {
  const { feedId } = await params;
  if (!validSegments([feedId])) return notFound();
  return proxyMutation(request, "POST", `/connectors/feeds/${feedId}/restore`, { withBody: false });
}

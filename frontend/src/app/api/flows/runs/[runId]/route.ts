import type { NextRequest } from "next/server";
import { notFound, proxyGet, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ runId: string }>;
}

// One run with its step records.
export async function GET(request: NextRequest, { params }: RouteParams) {
  const { runId } = await params;
  if (!validSegments([runId])) return notFound();
  return proxyGet(request, `/flows/runs/${runId}`);
}

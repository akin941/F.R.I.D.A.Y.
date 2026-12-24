import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ accountId: string }>;
}

// `enabled`, `personal` (empty-context turns when off) and `pairing_mode`.
export async function PATCH(request: NextRequest, { params }: RouteParams) {
  const { accountId } = await params;
  if (!validSegments([accountId])) return notFound();
  return proxyMutation(request, "PATCH", `/channels/accounts/${accountId}`);
}

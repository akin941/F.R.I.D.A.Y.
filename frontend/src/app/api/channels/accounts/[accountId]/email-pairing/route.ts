import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ accountId: string }>;
}

// `{"address"}` (Phase 16 D6): the owner starts an email pairing; the code
// comes back in this response only.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { accountId } = await params;
  if (!validSegments([accountId])) return notFound();
  return proxyMutation(request, "POST", `/channels/accounts/${accountId}/email-pairing`);
}

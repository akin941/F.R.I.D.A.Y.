import type { NextRequest } from "next/server";
import { notFound, proxyMutation, validSegments } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ messageId: string }>;
}

// Phase 18 D6: confirm a chat standing-intent draft (owner, web). The kind,
// subject and condition come from the stored draft server-side; the body may
// carry only `label` and `ttl_hours`.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { messageId } = await params;
  if (!validSegments([messageId])) return notFound();
  return proxyMutation(request, "POST", `/ai/intent-drafts/${messageId}/confirm`);
}

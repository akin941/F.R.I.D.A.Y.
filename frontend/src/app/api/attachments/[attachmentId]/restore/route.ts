import type { NextRequest } from "next/server";
import { notFound, proxyMutation, workspaceSuffix } from "@/lib/bff-proxy";
import { isValidUuid } from "@/lib/uuid";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ attachmentId: string }>;
}

// Phase 22 D10: back from the trash.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { attachmentId } = await params;
  if (!isValidUuid(attachmentId)) return notFound();
  const query = workspaceSuffix(request);
  if (typeof query !== "string") return query;
  return proxyMutation(request, "POST", `/attachments/${attachmentId}/restore`, {
    withBody: false,
    query,
  });
}

import type { NextRequest } from "next/server";
import { notFound, proxyMutation, workspaceSuffix } from "@/lib/bff-proxy";
import { isValidUuid } from "@/lib/uuid";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ attachmentId: string }>;
}

// Phase 22 D9: a document's text into the knowledge base. The backend decides
// what the choice means; nothing is defaulted here.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { attachmentId } = await params;
  if (!isValidUuid(attachmentId)) return notFound();
  const query = workspaceSuffix(request);
  if (typeof query !== "string") return query;
  return proxyMutation(request, "POST", `/attachments/${attachmentId}/to-knowledge`, { query });
}

import type { NextRequest } from "next/server";
import { notFound, proxyDelete, workspaceSuffix } from "@/lib/bff-proxy";
import { isValidUuid } from "@/lib/uuid";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ attachmentId: string }>;
}

// Phase 22 D10: to the trash (reversible, ADR-009).
export async function DELETE(request: NextRequest, { params }: RouteParams) {
  const { attachmentId } = await params;
  if (!isValidUuid(attachmentId)) return notFound();
  const query = workspaceSuffix(request);
  if (typeof query !== "string") return query;
  return proxyDelete(request, `/attachments/${attachmentId}${query}`);
}

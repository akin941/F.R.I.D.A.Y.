import type { NextRequest } from "next/server";
import { notFound, proxyMutation } from "@/lib/bff-proxy";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ questionId: string }>;
}

// Phase 23 D11: one answer becomes a memory proposal the owner approves.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { questionId } = await params;
  if (!/^[a-z]{1,32}$/.test(questionId)) return notFound();
  return proxyMutation(request, "POST", `/memory/intro/${questionId}`);
}

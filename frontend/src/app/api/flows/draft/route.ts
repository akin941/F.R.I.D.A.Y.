import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyMutation, workspaceSuffix } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 14 branch 5: the assistant drafts a definition from the owner's
// words. Nothing is saved; the owner saves and approves the draft.
export async function POST(request: NextRequest) {
  const suffix = workspaceSuffix(request);
  if (suffix instanceof NextResponse) return suffix;
  return proxyMutation(request, "POST", `/flows/draft${suffix}`);
}

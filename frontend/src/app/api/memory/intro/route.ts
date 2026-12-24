import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// "Tanışalım" (Phase 23 D11): the questions and the owner's answers so far.
// Owner, web session; always the personal workspace.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/memory/intro");
}

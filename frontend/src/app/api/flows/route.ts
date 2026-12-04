import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyGet, proxyMutation, workspaceSuffix } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 14 (ADR-019): the workspace's flows (owner, web session).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/flows", { required: ["workspace"], uuids: ["workspace"] });
}

// A new flow and its first draft version (never approved here).
export async function POST(request: NextRequest) {
  const suffix = workspaceSuffix(request);
  if (suffix instanceof NextResponse) return suffix;
  return proxyMutation(request, "POST", `/flows${suffix}`);
}

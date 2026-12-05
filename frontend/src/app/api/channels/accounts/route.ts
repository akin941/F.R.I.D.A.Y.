import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyGet, proxyMutation, workspaceSuffix } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 16 D8: the owner's channel accounts (owner, web session, personal
// workspace; enforced by the backend).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/channels/accounts", { required: ["workspace"], uuids: ["workspace"] });
}

export async function POST(request: NextRequest) {
  const suffix = workspaceSuffix(request);
  if (suffix instanceof NextResponse) return suffix;
  return proxyMutation(request, "POST", `/channels/accounts${suffix}`);
}

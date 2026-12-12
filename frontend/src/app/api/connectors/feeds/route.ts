import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyGet, proxyMutation, workspaceSuffix } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 15 D4: the owner's RSS/Atom feeds (owner, web, personal workspace).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/connectors/feeds", {
    required: ["workspace"],
    optional: ["trashed"],
    uuids: ["workspace"],
  });
}

export async function POST(request: NextRequest) {
  const suffix = workspaceSuffix(request);
  if (suffix instanceof NextResponse) return suffix;
  return proxyMutation(request, "POST", `/connectors/feeds${suffix}`);
}

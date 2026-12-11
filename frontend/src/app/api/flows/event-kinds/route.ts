import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 20 D3: what an event trigger may name -- the kinds, their closed
// conditions and the workspace's subject candidates (owner, web session).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/flows/event-kinds", { required: ["workspace"], uuids: ["workspace"] });
}

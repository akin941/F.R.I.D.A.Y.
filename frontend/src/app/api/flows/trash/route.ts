import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// ADR-009: the workspace's trashed flows (owner, web session).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/flows/trash", { required: ["workspace"], uuids: ["workspace"] });
}

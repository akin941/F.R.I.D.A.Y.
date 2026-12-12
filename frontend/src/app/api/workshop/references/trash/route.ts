import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 7b D8/D13: the trashed pictures (no bytes; reads only).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/workshop/references/trash", {
    optional: ["workspace"],
    uuids: ["workspace"],
  });
}

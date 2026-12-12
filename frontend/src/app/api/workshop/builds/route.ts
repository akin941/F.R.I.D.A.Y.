import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 7 D7: live builds, newest first (`shelf=1` the shelf, `page=n`).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/workshop/builds", {
    optional: ["workspace", "shelf", "page"],
    uuids: ["workspace"],
  });
}

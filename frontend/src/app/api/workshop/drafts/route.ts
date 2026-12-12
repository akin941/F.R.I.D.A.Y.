import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 7b D4/D13: the live voice drafts, newest first (reads only).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/workshop/drafts", { optional: ["workspace"], uuids: ["workspace"] });
}

import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 7 D7/D12: the Workshop status probe. A 404 from the backend means
// the pack is off (its URLs are not mounted); the nav hides the item.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/workshop/status", { optional: ["workspace"], uuids: ["workspace"] });
}

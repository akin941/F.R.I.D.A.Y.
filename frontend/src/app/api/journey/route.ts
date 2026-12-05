import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 18 D7: the learning timeline (owner, web, personal workspace). The
// cursor (`before`), the kind chip and the title search pass through; the
// backend validates them.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/journey", {
    optional: ["workspace", "kind", "q", "before"],
    uuids: ["workspace"],
  });
}

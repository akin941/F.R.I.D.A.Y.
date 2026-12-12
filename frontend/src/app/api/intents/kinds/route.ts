import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 18 D6/D7: the supported event kinds, each with its closed conditions
// and its current subjects (built by the owning app through `core.events`;
// labels are data, rendered as plain text).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/intents/kinds", { optional: ["workspace"], uuids: ["workspace"] });
}

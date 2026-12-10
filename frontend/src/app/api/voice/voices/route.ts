import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 19 D8: the voice catalogue and the current choices (owner, web session).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/voice/voices", { optional: ["workspace"], uuids: ["workspace"] });
}

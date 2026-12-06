import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 19 D7: what the "Yeni görsel" form may offer (sizes, provider
// classes, budget and storage left, today's count).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/media/options", {
    required: ["workspace"],
    uuids: ["workspace"],
  });
}

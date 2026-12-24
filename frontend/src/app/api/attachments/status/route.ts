import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 22 D10: limits and which models could answer (no model call).
// `personal_data=true` asks for a conversation that is already personal.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/attachments/status", {
    required: ["workspace"],
    optional: ["personal_data"],
    uuids: ["workspace"],
  });
}

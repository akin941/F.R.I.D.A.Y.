import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Pending pairing requests (Phase 16 D2).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/channels/pairing", { required: ["workspace"], uuids: ["workspace"] });
}

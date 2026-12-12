import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 7 D7/D10: trashed builds (ADR-009), restorable for TRASH_RETENTION_DAYS.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/workshop/builds/trash", {
    optional: ["workspace", "page"],
    uuids: ["workspace"],
  });
}

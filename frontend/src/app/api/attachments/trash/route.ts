import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 22 D10: the trashed attachments (metadata only), 50 a page.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/attachments/trash", {
    required: ["workspace"],
    optional: ["page"],
    uuids: ["workspace"],
  });
}

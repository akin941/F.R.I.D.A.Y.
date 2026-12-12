import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 19 D7: the owner's generated images (personal workspace, web only;
// authorization stays in the backend). `trashed=1` lists the trash.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/media/images", {
    required: ["workspace"],
    optional: ["trashed"],
    uuids: ["workspace"],
  });
}

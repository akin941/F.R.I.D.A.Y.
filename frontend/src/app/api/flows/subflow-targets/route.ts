import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 21 D6: what a `subflow` step may call -- the workspace's live, on
// flows approved with the `subflow` trigger (owner, web session).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/flows/subflow-targets", { required: ["workspace"], uuids: ["workspace"] });
}

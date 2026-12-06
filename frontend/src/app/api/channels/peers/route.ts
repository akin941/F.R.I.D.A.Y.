import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

export async function GET(request: NextRequest) {
  return proxyGet(request, "/channels/peers", { required: ["workspace"], uuids: ["workspace"] });
}

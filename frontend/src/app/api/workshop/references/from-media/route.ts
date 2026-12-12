import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyMutation } from "@/lib/bff-proxy";
import { optionalWorkspace } from "@/lib/workshop/bff";

export const runtime = "nodejs";

// Phase 7b branch 5 (D8/D13): copy one of the owner's generated images into a
// picture (`{image_id, provider_class}`, JSON). The backend reads it through
// media's own service and sanitises it again; no model call.
export async function POST(request: NextRequest) {
  const query = optionalWorkspace(request.nextUrl.searchParams);
  if (query === null) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  return proxyMutation(request, "POST", "/workshop/references/from-media", { query });
}

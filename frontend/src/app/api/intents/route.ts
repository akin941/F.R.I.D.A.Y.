import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { isValidUuid } from "@/lib/uuid";
import { proxyGet, proxyMutation } from "@/lib/bff-proxy";

export const runtime = "nodejs";

// Phase 18 D6/D7: standing intents (owner, web, personal workspace). The
// backend defaults to the owner's personal workspace; `workspace` is
// optional and must be a UUID when present.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/intents", { optional: ["workspace", "trashed"], uuids: ["workspace"] });
}

// The `/journey` form's create: `{event_kind, subject?, condition?, label?,
// ttl_hours?}`; the subject is re-validated by the owning app server-side.
export async function POST(request: NextRequest) {
  const workspace = request.nextUrl.searchParams.get("workspace");
  if (workspace && !isValidUuid(workspace)) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  const suffix = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return proxyMutation(request, "POST", `/intents${suffix}`);
}

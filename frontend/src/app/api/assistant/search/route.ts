import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";

export const runtime = "nodejs";

/** Phase 17 D6: the backend's own cap; longer queries never leave the BFF. */
const SEARCH_QUERY_MAX_CHARS = 200;

// Phase 17 D6: search the caller's own past conversations (web session).
// The backend scopes every row (for_actor, own conversations only) and
// throttles with the `chat` scope; the BFF validates the workspace id, the
// query length and the limit before anything is forwarded.
export async function GET(request: NextRequest) {
  const q = request.nextUrl.searchParams.get("q") ?? "";
  if (q.length > SEARCH_QUERY_MAX_CHARS) {
    return NextResponse.json(
      { detail: `q must be at most ${SEARCH_QUERY_MAX_CHARS} characters.`, code: "invalid" },
      { status: 400 },
    );
  }
  const limit = request.nextUrl.searchParams.get("limit");
  if (limit !== null && !/^\d{1,2}$/.test(limit)) {
    return NextResponse.json({ detail: "limit must be a number.", code: "invalid" }, { status: 400 });
  }
  return proxyGet(request, "/assistant/search", {
    required: ["q"],
    optional: ["workspace", "limit"],
    uuids: ["workspace"],
  });
}

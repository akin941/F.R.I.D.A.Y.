import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyMutation } from "@/lib/bff-proxy";
import { optionalWorkspace } from "@/lib/workshop/bff";

export const runtime = "nodejs";

// Phase 7 D6/D7: `POST calls` -- `{text, mode, build?, provider_class?}`
// -> 202 `{call}` (the body is forwarded; the page polls the call). The
// only Workshop request that spends money: the owner's click is the
// confirm and the backend's caps bound it.
export async function POST(request: NextRequest) {
  const query = optionalWorkspace(request.nextUrl.searchParams);
  if (query === null) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  return proxyMutation(request, "POST", "/workshop/calls", { acceptedBody: true, query });
}

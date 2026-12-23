import { NextResponse } from "next/server";
import { backendFetch } from "@/lib/backend-fetch";
import { getAccessToken } from "@/lib/auth-cookies";

export const runtime = "nodejs";

/**
 * Read-only proxy for `GET /api/v1/hud/brain` (Phase 23 D9): this month's AI
 * spend against the limit and the brain's state. The backend answers the
 * owner's web session only.
 */
export async function GET() {
  const accessToken = await getAccessToken();
  if (!accessToken) {
    return NextResponse.json(
      { detail: "Not authenticated.", code: "not_authenticated" },
      { status: 401 },
    );
  }

  const response = await backendFetch("/hud/brain", { accessToken });
  const body = await response.json().catch(() => ({}));
  return NextResponse.json(body, {
    status: response.status,
    headers: { "Cache-Control": "private, no-store" },
  });
}

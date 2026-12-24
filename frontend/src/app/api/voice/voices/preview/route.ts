import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { getAccessToken } from "@/lib/auth-cookies";
import { rejectCrossOrigin, rejectNonJson } from "@/lib/csrf";
import { env } from "@/lib/env";
import { isValidUuid } from "@/lib/uuid";

export const runtime = "nodejs";

/**
 * `POST /api/voice/voices/preview` (Phase 19 D8): the language's fixed
 * preview sentence spoken by one catalogue voice -> the backend's checked
 * `audio/wav`, streamed back unmodified. Only `language`, `provider` and
 * `voice` are forwarded (never text). Errors come back as the backend's
 * JSON body (stable `code`).
 */
export async function POST(request: NextRequest) {
  const originError = rejectCrossOrigin(request);
  if (originError) return originError;
  const contentTypeError = rejectNonJson(request);
  if (contentTypeError) return contentTypeError;

  const workspace = request.nextUrl.searchParams.get("workspace");
  if (workspace && !isValidUuid(workspace)) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }

  const accessToken = await getAccessToken();
  if (!accessToken) {
    return NextResponse.json({ detail: "Not authenticated." }, { status: 401 });
  }

  let payload: Record<string, unknown>;
  try {
    payload = (await request.json()) as Record<string, unknown>;
  } catch {
    return NextResponse.json({ detail: "Invalid JSON body." }, { status: 400 });
  }
  const body: Record<string, string> = {};
  for (const key of ["language", "provider", "voice"]) {
    if (typeof payload?.[key] === "string") body[key] = payload[key] as string;
  }

  const suffix = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  const upstream = await fetch(`${env.BACKEND_API_URL}/voice/voices/preview${suffix}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "audio/wav",
      Authorization: `Bearer ${accessToken}`,
    },
    body: JSON.stringify(body),
    signal: request.signal,
    cache: "no-store",
  });

  const contentType = upstream.headers.get("content-type") ?? "";
  if (!upstream.ok || !upstream.body || !contentType.startsWith("audio/wav")) {
    const errorBody = await upstream.json().catch(() => ({}));
    const headers: Record<string, string> = {};
    const retryAfter = upstream.headers.get("retry-after");
    if (retryAfter) headers["Retry-After"] = retryAfter;
    // A 200 that is not audio/wav is never passed on as audio.
    return NextResponse.json(errorBody, { status: upstream.ok ? 502 : upstream.status, headers });
  }

  const headers: Record<string, string> = { "Content-Type": "audio/wav", "Cache-Control": "no-store" };
  const length = upstream.headers.get("content-length");
  if (length) headers["Content-Length"] = length;
  return new Response(upstream.body, { status: upstream.status, headers });
}

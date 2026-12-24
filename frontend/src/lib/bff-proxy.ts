import "server-only";
import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { backendFetch } from "@/lib/backend-fetch";
import { getAccessToken } from "@/lib/auth-cookies";
import { rejectCrossOrigin, rejectNonJson } from "@/lib/csrf";
import { isValidUuid } from "@/lib/uuid";

/**
 * Shared plumbing for the Phase 5 branch 9 BFF routes (connectors,
 * deploys, the harness PR panel) -- the same discipline every hand-written
 * route follows: path segments validated before interpolation, the
 * Origin/Content-Type checks before any cookie or backend access on a
 * mutation, the bearer token only server-side, and the backend's status
 * and body forwarded as-is (authorization stays in the backend).
 */

const NOT_FOUND = () => NextResponse.json({ detail: "Not found." }, { status: 404 });
const NOT_AUTHENTICATED = () =>
  NextResponse.json({ detail: "Not authenticated." }, { status: 401 });

/** A connector name as the backend names manifests (`[a-z][a-z0-9_]*`). */
const CONNECTOR_NAME = /^[a-z][a-z0-9_]{0,63}$/;

export function isConnectorName(value: string): boolean {
  return CONNECTOR_NAME.test(value);
}

/** A core-block label as the backend names it (`self`, `current_focus`, ...). */
export function isCoreBlockLabel(value: string): boolean {
  return /^[a-z_]{1,32}$/.test(value);
}

/** Every segment must be a UUID (or pass `check`) before it reaches a backend path. */
export function validSegments(
  segments: string[],
  check: (value: string) => boolean = isValidUuid,
): boolean {
  return segments.every((segment) => check(segment));
}

interface QuerySpec {
  /** Params that must be present (400 otherwise). */
  required?: string[];
  /** Params forwarded when present. */
  optional?: string[];
  /** Params that, when present, must be UUIDs (400 otherwise). */
  uuids?: string[];
}

function forwardQuery(request: NextRequest, spec: QuerySpec): URLSearchParams | NextResponse {
  const source = request.nextUrl.searchParams;
  const query = new URLSearchParams();
  for (const name of spec.required ?? []) {
    const value = source.get(name);
    if (!value) {
      return NextResponse.json({ detail: `${name} query parameter is required.` }, { status: 400 });
    }
    query.set(name, value);
  }
  for (const name of spec.optional ?? []) {
    const value = source.get(name);
    if (value) query.set(name, value);
  }
  for (const name of spec.uuids ?? []) {
    const value = query.get(name);
    if (value && !isValidUuid(value)) {
      return NextResponse.json({ detail: `${name} must be a valid UUID.` }, { status: 400 });
    }
  }
  return query;
}

async function forward(response: Response, emptyBody: unknown, acceptedBody = false) {
  if ((response.status === 202 && !acceptedBody) || response.status === 204) {
    return new NextResponse(null, { status: response.status });
  }
  const body = await response.json().catch(() => emptyBody);
  return NextResponse.json(body, { status: response.status });
}

/** GET `backendPath` (+ the allowed query params) with the session's token. */
export async function proxyGet(
  request: NextRequest,
  backendPath: string,
  spec: QuerySpec = {},
  emptyBody: unknown = {},
) {
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const query = forwardQuery(request, spec);
  if (query instanceof NextResponse) return query;
  const suffix = query.size > 0 ? `?${query.toString()}` : "";
  const response = await backendFetch(`${backendPath}${suffix}`, { accessToken });
  return forward(response, emptyBody);
}

/**
 * A mutation (POST/PUT/PATCH) to `backendPath`. Origin and Content-Type
 * are checked first, then the session; `withBody` forwards the JSON body.
 */
export async function proxyMutation(
  request: NextRequest,
  method: "POST" | "PUT" | "PATCH",
  backendPath: string,
  {
    withBody = true,
    acceptedBody = false,
    query = "",
  }: {
    withBody?: boolean;
    /** Forward a 202's JSON body (e.g. the Workshop's `{call}`) instead of dropping it. */
    acceptedBody?: boolean;
    /** An already validated `?...` suffix for the backend path. */
    query?: string;
  } = {},
) {
  const originError = rejectCrossOrigin(request);
  if (originError) return originError;
  const contentTypeError = rejectNonJson(request);
  if (contentTypeError) return contentTypeError;

  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();

  let payload: unknown = undefined;
  if (withBody) {
    try {
      payload = await request.json();
    } catch {
      return NextResponse.json({ detail: "Invalid JSON body." }, { status: 400 });
    }
  }
  const response = await backendFetch(`${backendPath}${query}`, { method, accessToken, body: payload });
  return forward(response, {}, acceptedBody);
}

/** A body-less DELETE to `backendPath` (Origin checked first, then the session). */
export async function proxyDelete(request: NextRequest, backendPath: string) {
  const originError = rejectCrossOrigin(request);
  if (originError) return originError;
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const response = await backendFetch(backendPath, { method: "DELETE", accessToken });
  return forward(response, {});
}

/**
 * The `?workspace=<uuid>` suffix for a backend path, or a 400 response when
 * it is missing or not a UUID (mutations that scope by query string).
 */
export function workspaceSuffix(request: NextRequest): string | NextResponse {
  const workspace = request.nextUrl.searchParams.get("workspace");
  if (!workspace) {
    return NextResponse.json({ detail: "workspace query parameter is required." }, { status: 400 });
  }
  if (!isValidUuid(workspace)) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  return `?workspace=${encodeURIComponent(workspace)}`;
}

export { NOT_FOUND as notFound };

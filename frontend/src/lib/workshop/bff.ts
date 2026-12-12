import "server-only";
import { NextResponse } from "next/server";
import { getAccessToken } from "@/lib/auth-cookies";
import { backendFetch } from "@/lib/backend-fetch";
import { isValidUuid } from "@/lib/uuid";

/**
 * Shared plumbing for the Workshop BFF routes (Phase 7 brief D7, D12):
 * every segment is validated before it reaches a backend path, the bearer
 * token stays server-side, and the backend's status and body are forwarded
 * (authorization stays in the backend). The mesh and the two downloads
 * pass the backend's bytes through unchanged, never parsed into HTML.
 */

const NOT_FOUND = () => NextResponse.json({ detail: "Not found." }, { status: 404 });
const NOT_AUTHENTICATED = () => NextResponse.json({ detail: "Not authenticated." }, { status: 401 });

/** A version number as the backend routes it (`<int:number>`, 1..). */
export function isVersionNumber(value: string): boolean {
  return /^[1-9][0-9]{0,5}$/.test(value);
}

export function validBuildVersion(buildId: string, number: string): boolean {
  return isValidUuid(buildId) && isVersionNumber(number);
}

/** The optional `?workspace=<uuid>` suffix: "" when absent, null when malformed. */
export function optionalWorkspace(searchParams: URLSearchParams): string | null {
  const workspace = searchParams.get("workspace");
  if (!workspace) return "";
  return isValidUuid(workspace) ? `?workspace=${workspace}` : null;
}

async function upstreamError(upstream: Response) {
  const body = await upstream.json().catch(() => ({}));
  return NextResponse.json(body, { status: upstream.status });
}

/**
 * `GET …/versions/<n>/mesh`: the backend's JSON passed through as text
 * (no re-serialisation of a multi-megabyte body), with its immutable
 * `Cache-Control` (versions never change). Anything but JSON is a 502.
 */
export async function proxyMesh(backendPath: string) {
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const upstream = await backendFetch(backendPath, { accessToken });
  if (!upstream.ok) return upstreamError(upstream);
  const type = (upstream.headers.get("content-type") ?? "").split(";")[0]!.trim().toLowerCase();
  if (type !== "application/json") {
    await upstream.body?.cancel().catch(() => undefined);
    return NextResponse.json({ detail: "Unexpected mesh body." }, { status: 502 });
  }
  return new Response(await upstream.text(), {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": upstream.headers.get("cache-control") ?? "private, no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

const DOWNLOADS = {
  stl: { type: "model/stl", disposition: /^attachment; filename="workshop-[0-9a-f]{8}-v[1-9][0-9]{0,5}\.stl"$/ },
  json: {
    type: "application/json",
    disposition: /^attachment; filename="workshop-[0-9a-f]{8}-v[1-9][0-9]{0,5}\.json"$/,
  },
} as const;

/**
 * `GET …/versions/<n>/export.(stl|json)`: streamed through with the
 * backend's own headers, provided they are the expected ones -- the
 * declared type and an `attachment` whose filename is the fixed
 * `workshop-<id prefix>-v<n>.<ext>` pattern (never the title, brief D7).
 * Otherwise a 502: nothing else is ever served from these URLs. The page
 * links here with a plain `<a download>`; no Blob is built anywhere (D9).
 */
export async function proxyDownload(backendPath: string, format: keyof typeof DOWNLOADS) {
  const accessToken = await getAccessToken();
  if (!accessToken) return NOT_AUTHENTICATED();
  const expected = DOWNLOADS[format];
  // JSON is listed too: the backend views negotiate with their JSON renderer
  // (an error body), then answer with the file itself.
  const upstream = await backendFetch(backendPath, {
    accessToken,
    accept: `${expected.type}, application/json;q=0.9`,
  });
  if (!upstream.ok) return upstreamError(upstream);
  const type = (upstream.headers.get("content-type") ?? "").split(";")[0]!.trim().toLowerCase();
  const disposition = upstream.headers.get("content-disposition") ?? "";
  if (type !== expected.type || !expected.disposition.test(disposition) || !upstream.body) {
    await upstream.body?.cancel().catch(() => undefined);
    return NextResponse.json({ detail: "Unexpected download." }, { status: 502 });
  }
  const headers: Record<string, string> = {
    "Content-Type": upstream.headers.get("content-type") ?? expected.type,
    "Content-Disposition": disposition,
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
  };
  const length = upstream.headers.get("content-length");
  if (length && /^[0-9]+$/.test(length)) headers["Content-Length"] = length;
  return new Response(upstream.body, { status: 200, headers });
}

export { NOT_FOUND as notFound };

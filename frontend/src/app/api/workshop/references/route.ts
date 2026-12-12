import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { proxyGet } from "@/lib/bff-proxy";
import { rejectCrossOrigin, rejectNonMultipart } from "@/lib/csrf";
import { optionalWorkspace, proxyReferenceUpload } from "@/lib/workshop/bff";

export const runtime = "nodejs";

// Phase 7b D8/D13: the pictures (no bytes; reads only).
export async function GET(request: NextRequest) {
  return proxyGet(request, "/workshop/references", { optional: ["workspace"], uuids: ["workspace"] });
}

// Phase 7b D8/D13: one picture upload (`multipart/form-data`: `image`,
// `provider_class`), streamed through with the backend's size cap. The page
// re-encodes the picture first (D12); the backend sanitises it anyway.
export async function POST(request: NextRequest) {
  const originError = rejectCrossOrigin(request);
  if (originError) return originError;
  const contentTypeError = rejectNonMultipart(request);
  if (contentTypeError) return contentTypeError;
  const query = optionalWorkspace(request.nextUrl.searchParams);
  if (query === null) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  return proxyReferenceUpload(request, `/workshop/references${query}`);
}

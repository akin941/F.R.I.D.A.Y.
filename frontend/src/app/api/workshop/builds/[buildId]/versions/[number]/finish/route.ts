import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { rejectCrossOrigin, rejectNonMultipart } from "@/lib/csrf";
import { notFound, optionalWorkspace, proxyReferenceUpload, validBuildVersion } from "@/lib/workshop/bff";

export const runtime = "nodejs";

interface RouteParams {
  params: Promise<{ buildId: string; number: string }>;
}

// Phase 7b D11/D13: a studio finish (`multipart/form-data`: the stage
// `snapshot` and `style`, `note`, `size`, `provider_class`), streamed
// through with the same cap as a picture upload. The backend stores the
// snapshot as a media reference and PROPOSES the gated `image_generate`
// card; nothing runs until the owner approves it on /approvals.
export async function POST(request: NextRequest, { params }: RouteParams) {
  const { buildId, number } = await params;
  if (!validBuildVersion(buildId, number)) return notFound();
  const originError = rejectCrossOrigin(request);
  if (originError) return originError;
  const contentTypeError = rejectNonMultipart(request);
  if (contentTypeError) return contentTypeError;
  const query = optionalWorkspace(request.nextUrl.searchParams);
  if (query === null) {
    return NextResponse.json({ detail: "workspace must be a valid UUID." }, { status: 400 });
  }
  return proxyReferenceUpload(request, `/workshop/builds/${buildId}/versions/${number}/finish${query}`);
}

import type { NextRequest } from "next/server";
import { proxyAttachmentUpload } from "@/lib/attachments/bff";
import { proxyGet, workspaceSuffix } from "@/lib/bff-proxy";
import { rejectCrossOrigin, rejectNonMultipart } from "@/lib/csrf";

export const runtime = "nodejs";

// Phase 22 D10: the live attachments (metadata only), 50 a page. The composer
// reads it to see which of its files are gone.
export async function GET(request: NextRequest) {
  return proxyGet(request, "/attachments", {
    required: ["workspace"],
    optional: ["page"],
    uuids: ["workspace"],
  });
}

// Phase 22 D10/D15: one file (`multipart/form-data`, part `file`) into the
// attachment store. No model is called.
export async function POST(request: NextRequest) {
  const originError = rejectCrossOrigin(request);
  if (originError) return originError;
  const contentTypeError = rejectNonMultipart(request);
  if (contentTypeError) return contentTypeError;
  const query = workspaceSuffix(request);
  if (typeof query !== "string") return query;
  return proxyAttachmentUpload(request, `/attachments${query}`);
}

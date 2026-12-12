import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 7b D8/D13: the picture BFF routes (upload with a streamed size cap,
// list, image with a signature check, trash/restore).

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({
  cookies: () => cookiesMock(),
}));

function cookieStore(accessToken?: string) {
  return {
    get: (name: string) => (name === "friday_access" && accessToken ? { name, value: accessToken } : undefined),
  };
}

const WS = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const REF = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
const ORIGIN = "http://localhost:3001";
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13]);

function uploadRequest(formData: FormData, headers: Record<string, string> = {}, query = `?workspace=${WS}`) {
  const request = new NextRequest(`${ORIGIN}/api/workshop/references${query}`, {
    method: "POST",
    headers: { origin: ORIGIN, ...headers },
    body: formData,
  });
  // Same jsdom-vs-undici workaround as the voice upload route test.
  request.formData = async () => formData;
  return request;
}

function sampleForm() {
  const form = new FormData();
  form.set("image", new File([PNG], "upload.png", { type: "image/png" }), "reference.png");
  form.set("provider_class", "local");
  return form;
}

function params(referenceId: string) {
  return { params: Promise.resolve({ referenceId }) };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
  cookiesMock.mockResolvedValue(cookieStore("token"));
});

describe("POST /api/workshop/references", () => {
  it("rejects a foreign Origin and a non-multipart body before the backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/references/route");
    expect((await POST(uploadRequest(sampleForm(), { origin: "https://evil.example" }))).status).toBe(403);
    expect((await POST(uploadRequest(sampleForm(), { "content-type": "application/json" }))).status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("refuses a bad workspace and a missing session", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/references/route");
    expect((await POST(uploadRequest(sampleForm(), {}, "?workspace=nope"))).status).toBe(400);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await POST(uploadRequest(sampleForm()))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards the FormData body and returns the stored picture", async () => {
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify({ reference: { id: REF } }), { status: 201 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/references/route");
    const response = await POST(uploadRequest(sampleForm()));
    expect(response.status).toBe(201);
    expect(await response.json()).toEqual({ reference: { id: REF } });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(new RegExp(`/workshop/references\\?workspace=${WS}$`));
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
  });

  it("answers 413 workshop_reference_too_large on a declared oversize body", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/references/route");
    const { MAX_REFERENCE_UPLOAD_BYTES } = await import("@/lib/workshop/bff");
    const response = await POST(
      uploadRequest(sampleForm(), { "content-length": String(MAX_REFERENCE_UPLOAD_BYTES + 1) }),
    );
    expect(response.status).toBe(413);
    expect((await response.json()).code).toBe("workshop_reference_too_large");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("counts the streamed bytes before formData() or the backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { MAX_REFERENCE_UPLOAD_BYTES } = await import("@/lib/workshop/bff");
    const request = uploadRequest(sampleForm());
    const oversized = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array(MAX_REFERENCE_UPLOAD_BYTES));
        controller.enqueue(new Uint8Array(1));
        controller.close();
      },
    });
    request.clone = () => ({ body: oversized }) as unknown as NextRequest;
    const formDataSpy = vi.fn(request.formData);
    request.formData = formDataSpy;
    const { POST } = await import("@/app/api/workshop/references/route");
    const response = await POST(request);
    expect(response.status).toBe(413);
    expect((await response.json()).code).toBe("workshop_reference_too_large");
    expect(formDataSpy).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("passes the backend's own refusal through", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ code: "workshop_reference_daily_cap" }), { status: 429 })),
    );
    const { POST } = await import("@/app/api/workshop/references/route");
    const response = await POST(uploadRequest(sampleForm()));
    expect(response.status).toBe(429);
    expect(await response.json()).toEqual({ code: "workshop_reference_daily_cap" });
  });
});

describe("GET /api/workshop/references and /trash", () => {
  it("lists with the workspace query only", async () => {
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify({ references: [] }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/workshop/references/route");
    const { GET: GET_TRASH } = await import("@/app/api/workshop/references/trash/route");
    expect((await GET(new NextRequest(`${ORIGIN}/api/workshop/references?workspace=${WS}&x=1`))).status).toBe(200);
    expect((await GET_TRASH(new NextRequest(`${ORIGIN}/api/workshop/references/trash?workspace=${WS}`))).status).toBe(
      200,
    );
    expect(fetchMock.mock.calls.map(([url]) => url.replace(/^.*\/api\/v1/, ""))).toEqual([
      `/workshop/references?workspace=${WS}`,
      `/workshop/references/trash?workspace=${WS}`,
    ]);
    expect((await GET(new NextRequest(`${ORIGIN}/api/workshop/references?workspace=bad`))).status).toBe(400);
  });
});

describe("GET /api/workshop/references/[id]/image", () => {
  it("passes a PNG on with the media headers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(PNG, { status: 200, headers: { "content-type": "image/png" } })),
    );
    const { GET } = await import("@/app/api/workshop/references/[referenceId]/image/route");
    const response = await GET(new NextRequest(`${ORIGIN}/api/workshop/references/${REF}/image`), params(REF));
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toBe("image/png");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("content-security-policy")).toBe("default-src 'none'; sandbox");
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(PNG);
  });

  it.each([
    ["image/svg+xml", PNG],
    ["image/jpeg", PNG],
    ["text/html", new TextEncoder().encode("<script>")],
    ["image/png", new TextEncoder().encode("<svg onload=x>")],
  ])("refuses an upstream %s whose bytes do not match", async (type, body) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { status: 200, headers: { "content-type": type } })));
    const { GET } = await import("@/app/api/workshop/references/[referenceId]/image/route");
    const response = await GET(new NextRequest(`${ORIGIN}/api/workshop/references/${REF}/image`), params(REF));
    expect(response.status).toBe(502);
  });

  it("404s a bad id before the backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/workshop/references/[referenceId]/image/route");
    const response = await GET(new NextRequest(`${ORIGIN}/api/workshop/references/x/image`), params("../x"));
    expect(response.status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("POST /api/workshop/references/[id]/trash and /restore", () => {
  it.each(["trash", "restore"] as const)("%s checks Origin and forwards without a body", async (action) => {
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify({ reference: { id: REF } }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { POST } =
      action === "trash"
        ? await import("@/app/api/workshop/references/[referenceId]/trash/route")
        : await import("@/app/api/workshop/references/[referenceId]/restore/route");
    const url = `${ORIGIN}/api/workshop/references/${REF}/${action}?workspace=${WS}`;
    const foreign = new NextRequest(url, {
      method: "POST",
      headers: { origin: "https://evil.example", "content-type": "application/json" },
    });
    expect((await POST(foreign, params(REF))).status).toBe(403);
    const ok = new NextRequest(url, {
      method: "POST",
      headers: { origin: ORIGIN, "content-type": "application/json" },
    });
    expect((await POST(ok, params(REF))).status).toBe(200);
    const [backendUrl, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(backendUrl).toMatch(new RegExp(`/workshop/references/${REF}/${action}\\?workspace=${WS}$`));
    expect(init.body).toBeUndefined();
    expect((await POST(ok, params("nope"))).status).toBe(404);
  });
});

import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 7b D11/D13 (branch 5): the studio finish BFF routes (multipart
// snapshot with the picture upload's cap, the finishes list) and
// "from the media library" (JSON).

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
const BUILD = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const IMAGE = "ffffffff-ffff-4fff-8fff-ffffffffffff";
const ORIGIN = "http://localhost:3001";
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13]);

function finishRequest(formData: FormData, headers: Record<string, string> = {}, query = `?workspace=${WS}`) {
  const request = new NextRequest(`${ORIGIN}/api/workshop/builds/${BUILD}/versions/2/finish${query}`, {
    method: "POST",
    headers: { origin: ORIGIN, ...headers },
    body: formData,
  });
  // Same jsdom-vs-undici workaround as the picture upload route test.
  request.formData = async () => formData;
  return request;
}

function sampleForm() {
  const form = new FormData();
  form.set("snapshot", new File([PNG], "snapshot.png", { type: "image/png" }), "snapshot.png");
  form.set("style", "studio");
  return form;
}

function params(buildId: string, number: string) {
  return { params: Promise.resolve({ buildId, number }) };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
  cookiesMock.mockResolvedValue(cookieStore("token"));
});

describe("POST /api/workshop/builds/<id>/versions/<n>/finish", () => {
  it("validates the segments, the Origin, the body type and the workspace before the backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/builds/[buildId]/versions/[number]/finish/route");
    expect((await POST(finishRequest(sampleForm()), params("nope", "2"))).status).toBe(404);
    expect((await POST(finishRequest(sampleForm()), params(BUILD, "0"))).status).toBe(404);
    expect((await POST(finishRequest(sampleForm(), { origin: "https://evil.example" }), params(BUILD, "2"))).status).toBe(
      403,
    );
    expect(
      (await POST(finishRequest(sampleForm(), { "content-type": "application/json" }), params(BUILD, "2"))).status,
    ).toBe(403);
    expect((await POST(finishRequest(sampleForm(), {}, "?workspace=x"), params(BUILD, "2"))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("refuses a declared oversize body with the picture cap", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/builds/[buildId]/versions/[number]/finish/route");
    const { MAX_REFERENCE_UPLOAD_BYTES } = await import("@/lib/workshop/bff");
    const response = await POST(
      finishRequest(sampleForm(), { "content-length": String(MAX_REFERENCE_UPLOAD_BYTES + 1) }),
      params(BUILD, "2"),
    );
    expect(response.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards the FormData and passes the backend's answer through", async () => {
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify({ finish: { id: "x", state: "pending" } }), { status: 201 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/builds/[buildId]/versions/[number]/finish/route");
    const response = await POST(finishRequest(sampleForm()), params(BUILD, "2"));
    expect(response.status).toBe(201);
    expect(await response.json()).toEqual({ finish: { id: "x", state: "pending" } });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(new RegExp(`/workshop/builds/${BUILD}/versions/2/finish\\?workspace=${WS}$`));
    expect(init.body).toBeInstanceOf(FormData);
  });

  it("passes a refusal through", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ code: "workshop_finish_pending" }), { status: 409 })),
    );
    const { POST } = await import("@/app/api/workshop/builds/[buildId]/versions/[number]/finish/route");
    const response = await POST(finishRequest(sampleForm()), params(BUILD, "2"));
    expect(response.status).toBe(409);
    expect((await response.json()).code).toBe("workshop_finish_pending");
  });
});

describe("GET /api/workshop/builds/<id>/finishes", () => {
  it("validates the id and proxies the list", async () => {
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify({ finishes: [] }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/workshop/builds/[buildId]/finishes/route");
    const request = new NextRequest(`${ORIGIN}/api/workshop/builds/${BUILD}/finishes`);
    expect((await GET(request, { params: Promise.resolve({ buildId: "nope" }) })).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
    const response = await GET(request, { params: Promise.resolve({ buildId: BUILD }) });
    expect(response.status).toBe(200);
    expect((fetchMock.mock.calls[0] as [string])[0]).toMatch(new RegExp(`/workshop/builds/${BUILD}/finishes$`));
  });
});

describe("POST /api/workshop/references/from-media", () => {
  function jsonRequest(body: unknown, headers: Record<string, string> = {}, query = `?workspace=${WS}`) {
    return new NextRequest(`${ORIGIN}/api/workshop/references/from-media${query}`, {
      method: "POST",
      headers: { origin: ORIGIN, "content-type": "application/json", ...headers },
      body: JSON.stringify(body),
    });
  }

  it("refuses a foreign Origin and a bad workspace before the backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/references/from-media/route");
    expect((await POST(jsonRequest({ image_id: IMAGE }, { origin: "https://evil.example" }))).status).toBe(403);
    expect((await POST(jsonRequest({ image_id: IMAGE }, {}, "?workspace=x"))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards the JSON body with the workspace", async () => {
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify({ reference: { id: "r" } }), { status: 201 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/workshop/references/from-media/route");
    const response = await POST(jsonRequest({ image_id: IMAGE, provider_class: "local" }));
    expect(response.status).toBe(201);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(new RegExp(`/workshop/references/from-media\\?workspace=${WS}$`));
    expect(JSON.parse(init.body as string)).toEqual({ image_id: IMAGE, provider_class: "local" });
  });
});

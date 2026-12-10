import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

function cookieStore(accessToken?: string) {
  return {
    get: (name: string) => (name === "friday_access" && accessToken ? { name, value: accessToken } : undefined),
  };
}

const ORIGIN = "http://localhost:3001";
const WAV = new Uint8Array([0x52, 0x49, 0x46, 0x46, 1, 2, 3, 4, 0x57, 0x41, 0x56, 0x45]);

function request(path: string, method: string, body?: unknown, headers: Record<string, string> = {}) {
  return new NextRequest(`${ORIGIN}${path}`, {
    method,
    headers: { origin: ORIGIN, "content-type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

describe("voice settings BFF routes", () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it("GET /api/voice/voices proxies the catalogue", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ languages: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/voice/voices/route");
    const response = await GET(request("/api/voice/voices", "GET"));
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ languages: [] });
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toMatch(/\/voice\/voices$/);
  });

  it("GET without a session is 401 and never reaches the backend", async () => {
    cookiesMock.mockResolvedValue(cookieStore());
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/voice/voices/route");
    expect((await GET(request("/api/voice/voices", "GET"))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("PUT /api/voice/preferences rejects a cross-origin request", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { PUT } = await import("@/app/api/voice/preferences/route");
    const response = await PUT(
      request("/api/voice/preferences", "PUT", { language: "tr" }, { origin: "https://evil.example" }),
    );
    expect(response.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("PUT /api/voice/preferences forwards the body and the backend status", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = vi.fn(
      async () => new Response(JSON.stringify({ code: "invalid", reason: "not_eligible" }), { status: 400 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { PUT } = await import("@/app/api/voice/preferences/route");
    const body = { language: "tr", provider: "cloud-tts", voice: "" };
    const response = await PUT(request("/api/voice/preferences", "PUT", body));
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ code: "invalid", reason: "not_eligible" });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/voice\/preferences$/);
    expect(init.method).toBe("PUT");
  });

  it("PUT rejects a malformed workspace before the backend", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { PUT } = await import("@/app/api/voice/preferences/route");
    const response = await PUT(request("/api/voice/preferences?workspace=nope", "PUT", { language: "tr" }));
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("POST preview streams the WAV and forwards only language, provider and voice", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = vi.fn(
      async () =>
        new Response(WAV, {
          status: 200,
          headers: { "content-type": "audio/wav", "content-length": String(WAV.byteLength) },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { POST } = await import("@/app/api/voice/voices/preview/route");
    const response = await POST(
      request("/api/voice/voices/preview", "POST", { language: "tr", provider: "p", voice: "", text: "CANARY" }),
    );
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toBe("audio/wav");
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(WAV);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/voice\/voices\/preview$/);
    expect(JSON.parse(init.body as string)).toEqual({ language: "tr", provider: "p", voice: "" });
  });

  it("POST preview never passes a non-WAV 200 on as audio", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html>", { status: 200, headers: { "content-type": "text/html" } })),
    );
    const { POST } = await import("@/app/api/voice/voices/preview/route");
    const response = await POST(request("/api/voice/voices/preview", "POST", { language: "tr" }));
    expect(response.status).toBe(502);
  });

  it("POST preview forwards a backend error and Retry-After", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ code: "throttled" }), {
            status: 429,
            headers: { "content-type": "application/json", "retry-after": "30" },
          }),
      ),
    );
    const { POST } = await import("@/app/api/voice/voices/preview/route");
    const response = await POST(request("/api/voice/voices/preview", "POST", { language: "tr" }));
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("30");
  });
});

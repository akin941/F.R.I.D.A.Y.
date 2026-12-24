import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({
  cookies: () => cookiesMock(),
}));

function cookieStore(accessToken?: string) {
  return {
    get: (name: string) =>
      name === "friday_access" && accessToken ? { name, value: accessToken } : undefined,
  };
}

function request(query = "") {
  return new NextRequest(`http://localhost:3001/api/setup${query}`);
}

describe("GET /api/setup", () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it("returns a coded 401 without calling the backend when there is no access cookie", async () => {
    cookiesMock.mockResolvedValue(cookieStore());
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/setup/route");
    const response = await GET(request());
    expect(response.status).toBe(401);
    expect((await response.json()).code).toBe("not_authenticated");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    [200, { items: [], next: null }],
    [403, { code: "channel_forbidden" }],
  ])("passes a %i through with the bearer token, never cached", async (status, body) => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify(body), { status }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/setup/route");
    const response = await GET(request());
    expect(response.status).toBe(status);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(await response.json()).toEqual(body);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("http://127.0.0.1:8001/api/v1/setup");
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer token");
  });

  it.each([
    ["?fresh=1", "/setup?fresh=1"],
    ["?fresh=yes&next=x", "/setup"],
  ])("forwards only the wish to look again (%s)", async (query, path) => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = vi.fn<(input: string) => Promise<Response>>(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/setup/route");
    await GET(request(query));
    expect(fetchMock.mock.calls[0]![0]).toBe(`http://127.0.0.1:8001/api/v1${path}`);
  });
});

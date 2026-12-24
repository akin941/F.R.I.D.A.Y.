import { beforeEach, describe, expect, it, vi } from "vitest";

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

describe("GET /api/hud/brain", () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it("returns a coded 401 without calling the backend when there is no access cookie", async () => {
    cookiesMock.mockResolvedValue(cookieStore());
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/hud/brain/route");
    const response = await GET();
    expect(response.status).toBe(401);
    expect((await response.json()).code).toBe("not_authenticated");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    [200, { brain: "none", month: null }],
    [403, { code: "channel_forbidden" }],
  ])("passes a %i through with the bearer token, never cached", async (status, body) => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => new Response(JSON.stringify(body), { status }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const { GET } = await import("@/app/api/hud/brain/route");
    const response = await GET();
    expect(response.status).toBe(status);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(await response.json()).toEqual(body);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("http://127.0.0.1:8001/api/v1/hud/brain");
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer token");
  });
});

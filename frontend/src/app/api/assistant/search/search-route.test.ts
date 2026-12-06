import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 17 D6 BFF route (/api/assistant/search): auth before the backend,
// the query required and capped at 200 characters, the workspace a UUID and
// the limit numeric -- all before anything is forwarded; the backend's
// status (403/404/429) is passed through as-is.

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({
  cookies: () => cookiesMock(),
}));

const WS = "22222222-2222-2222-2222-222222222222";

function cookieStore(accessToken?: string) {
  return {
    get: (name: string) =>
      name === "friday_access" && accessToken ? { name, value: accessToken } : undefined,
  };
}

const get = (query: string) =>
  new NextRequest(`http://localhost:3001/api/assistant/search${query}`, { method: "GET" });

function stubBackend(status = 200, body: unknown = { results: [] }) {
  const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
    async () => new Response(JSON.stringify(body), { status }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => {
  vi.resetAllMocks();
});

describe("session search route", () => {
  it("401 without a session cookie, nothing forwarded", async () => {
    const { GET } = await import("@/app/api/assistant/search/route");
    cookiesMock.mockResolvedValue(cookieStore());
    const fetchMock = stubBackend();
    expect((await GET(get(`?q=zeppelin&workspace=${WS}`))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["", "missing q"],
    ["?q=", "empty q"],
    [`?q=${"a".repeat(201)}`, "q over 200 chars"],
    ["?q=x&workspace=nope", "malformed workspace"],
    ["?q=x&limit=abc", "non-numeric limit"],
    ["?q=x&limit=999", "three-digit limit"],
  ])("400 before the backend: %s (%s)", async (query) => {
    const { GET } = await import("@/app/api/assistant/search/route");
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = stubBackend();
    expect((await GET(get(query))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards q, workspace and limit with the bearer token", async () => {
    const { GET } = await import("@/app/api/assistant/search/route");
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = stubBackend(200, { results: [{ message_id: "m1" }] });
    const q = encodeURIComponent('"zeppelin müzesi" -kapalı');
    const response = await GET(get(`?q=${q}&workspace=${WS}&limit=5&extra=drop`));
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ results: [{ message_id: "m1" }] });
    const [url, init] = fetchMock.mock.calls[0]!;
    const forwarded = new URL(url);
    expect(forwarded.pathname.endsWith("/assistant/search")).toBe(true);
    expect(forwarded.searchParams.get("q")).toBe('"zeppelin müzesi" -kapalı');
    expect(forwarded.searchParams.get("workspace")).toBe(WS);
    expect(forwarded.searchParams.get("limit")).toBe("5");
    expect(forwarded.searchParams.has("extra")).toBe(false);
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer token");
  });

  it.each([403, 404, 429])("passes the backend's %i through", async (status) => {
    const { GET } = await import("@/app/api/assistant/search/route");
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(status, { detail: "x", code: "c" });
    expect((await GET(get(`?q=zeppelin&workspace=${WS}`))).status).toBe(status);
  });
});

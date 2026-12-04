import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 15 D2 BFF routes: auth before the backend, Origin before cookies
// on mutations, ids and the workspace validated before interpolation.

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

const ID = "11111111-1111-1111-1111-111111111111";
const WS = "22222222-2222-2222-2222-222222222222";

const cookieStore = (token?: string) => ({
  get: (name: string) => (name === "friday_access" && token ? { name, value: token } : undefined),
});
const get = (path: string) => new NextRequest(`http://localhost:3001${path}`, { method: "GET" });
const mutate = (path: string, method: string, body?: unknown, origin = "http://localhost:3001") =>
  new NextRequest(`http://localhost:3001${path}`, {
    method,
    headers: { origin, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
function stubBackend(status = 200, body: unknown = {}) {
  const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
    async () => new Response(status === 204 ? null : JSON.stringify(body), { status }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const p = <T extends Record<string, string>>(value: T) => ({ params: Promise.resolve(value) });
type Handler = (r: NextRequest, c: unknown) => Promise<Response>;

beforeEach(() => vi.resetAllMocks());

describe("credential BFF routes", () => {
  it("GET list: auth, workspace required, trashed forwarded", async () => {
    const { GET } = (await import("@/app/api/connectors/credentials/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore());
    let fetchMock = stubBackend();
    expect((await GET(get(`/api/connectors/credentials?workspace=${WS}`), p({}))).status).toBe(401);
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/connectors/credentials"), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { results: [] });
    await GET(get(`/api/connectors/credentials?workspace=${WS}&trashed=1&x=2`), p({}));
    expect(fetchMock.mock.calls[0]![0].endsWith(`/connectors/credentials?workspace=${WS}&trashed=1`)).toBe(true);
  });

  const cases: [string, string, string, Record<string, string>, unknown, string, number][] = [
    ["@/app/api/connectors/credentials/route", "POST", `/api/connectors/credentials?workspace=${WS}`, {}, { name: "a" }, `/connectors/credentials?workspace=${WS}`, 201],
    ["@/app/api/connectors/credentials/[credentialId]/route", "DELETE", `/api/connectors/credentials/${ID}`, { credentialId: ID }, undefined, `/connectors/credentials/${ID}`, 204],
    ["@/app/api/connectors/credentials/[credentialId]/rotate/route", "POST", `/api/connectors/credentials/${ID}/rotate`, { credentialId: ID }, { value: "v" }, `/connectors/credentials/${ID}/rotate`, 200],
    ["@/app/api/connectors/feeds/route", "POST", `/api/connectors/feeds?workspace=${WS}`, {}, { name: "a", url: "https://x.example/" }, `/connectors/feeds?workspace=${WS}`, 201],
    ["@/app/api/connectors/feeds/[feedId]/route", "DELETE", `/api/connectors/feeds/${ID}`, { feedId: ID }, undefined, `/connectors/feeds/${ID}`, 204],
    ["@/app/api/connectors/feeds/[feedId]/restore/route", "POST", `/api/connectors/feeds/${ID}/restore`, { feedId: ID }, undefined, `/connectors/feeds/${ID}/restore`, 200],
    ["@/app/api/connectors/credentials/[credentialId]/restore/route", "POST", `/api/connectors/credentials/${ID}/restore`, { credentialId: ID }, undefined, `/connectors/credentials/${ID}/restore`, 200],
  ];

  it.each(cases)("%s %s: origin, ids, auth, then forwarded", async (mod, method, path, params, body, backend, status) => {
    const handler = ((await import(mod)) as Record<string, Handler>)[method]!;
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    expect((await handler(mutate(path, method, body, "https://evil.example"), p(params))).status).toBe(403);
    for (const key of Object.keys(params)) {
      expect((await handler(mutate(path, method, body), p({ ...params, [key]: "../x" }))).status).toBe(404);
    }
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await handler(mutate(path, method, body), p(params))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    fetchMock = stubBackend(status, { id: "x" });
    expect((await handler(mutate(path, method, body), p(params))).status).toBe(status);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url.endsWith(backend)).toBe(true);
    expect(init?.method).toBe(method);
  });
});

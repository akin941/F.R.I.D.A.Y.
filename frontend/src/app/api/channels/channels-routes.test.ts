import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 16 D8 BFF routes: auth before the backend, Origin before cookies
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

describe("channel BFF routes", () => {
  it.each([
    ["@/app/api/channels/accounts/route", "/api/channels/accounts", "/channels/accounts"],
    ["@/app/api/channels/peers/route", "/api/channels/peers", "/channels/peers"],
    ["@/app/api/channels/pairing/route", "/api/channels/pairing", "/channels/pairing"],
  ])("GET %s: auth, a UUID workspace required", async (mod, path, backend) => {
    const { GET } = (await import(mod)) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore());
    let fetchMock = stubBackend();
    expect((await GET(get(`${path}?workspace=${WS}`), p({}))).status).toBe(401);
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get(path), p({}))).status).toBe(400);
    expect((await GET(get(`${path}?workspace=nope`), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { results: [] });
    await GET(get(`${path}?workspace=${WS}&x=2`), p({}));
    expect(fetchMock.mock.calls[0]![0].endsWith(`${backend}?workspace=${WS}`)).toBe(true);
  });

  const cases: [string, string, string, Record<string, string>, unknown, string, number][] = [
    ["@/app/api/channels/accounts/route", "POST", `/api/channels/accounts?workspace=${WS}`, {}, { kind: "slack" }, `/channels/accounts?workspace=${WS}`, 201],
    ["@/app/api/channels/accounts/[accountId]/route", "PATCH", `/api/channels/accounts/${ID}`, { accountId: ID }, { personal: true }, `/channels/accounts/${ID}`, 200],
    ["@/app/api/channels/accounts/[accountId]/email-pairing/route", "POST", `/api/channels/accounts/${ID}/email-pairing`, { accountId: ID }, { address: "me@example.com" }, `/channels/accounts/${ID}/email-pairing`, 201],
    ["@/app/api/channels/peers/[peerId]/revoke/route", "POST", `/api/channels/peers/${ID}/revoke`, { peerId: ID }, {}, `/channels/peers/${ID}/revoke`, 200],
    ["@/app/api/channels/pairing/[requestId]/approve/route", "POST", `/api/channels/pairing/${ID}/approve`, { requestId: ID }, { code: "ABCD-EFGH" }, `/channels/pairing/${ID}/approve`, 201],
    ["@/app/api/channels/pairing/[requestId]/deny/route", "POST", `/api/channels/pairing/${ID}/deny`, { requestId: ID }, {}, `/channels/pairing/${ID}/deny`, 204],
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

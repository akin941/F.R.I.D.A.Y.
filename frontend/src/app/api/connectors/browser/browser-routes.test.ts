import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 17 D4 BFF routes: the browser allowlist (auth before the backend,
// Origin before cookies on mutations, ids and the workspace validated
// before interpolation) and the screenshot passthrough (a PNG or nothing).

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

const ID = "11111111-1111-1111-1111-111111111111";
const WS = "22222222-2222-2222-2222-222222222222";
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3]);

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
function stubBackend(status = 200, body: unknown = {}, headers: Record<string, string> = {}) {
  const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
    async () =>
      new Response(
        status === 204
          ? null
          : body instanceof Uint8Array
            ? (body as Uint8Array<ArrayBuffer>)
            : JSON.stringify(body),
        { status, headers },
      ),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const p = <T extends Record<string, string>>(value: T) => ({ params: Promise.resolve(value) });
type Handler = (r: NextRequest, c: unknown) => Promise<Response>;

beforeEach(() => vi.resetAllMocks());

describe("browser allowlist BFF routes", () => {
  it("GET list: auth, workspace required and a UUID, trashed forwarded", async () => {
    const { GET } = (await import("@/app/api/connectors/browser/hosts/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore());
    let fetchMock = stubBackend();
    expect((await GET(get(`/api/connectors/browser/hosts?workspace=${WS}`), p({}))).status).toBe(401);
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/connectors/browser/hosts"), p({}))).status).toBe(400);
    expect((await GET(get("/api/connectors/browser/hosts?workspace=../x"), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { results: [] });
    await GET(get(`/api/connectors/browser/hosts?workspace=${WS}&trashed=1&x=2`), p({}));
    expect(fetchMock.mock.calls[0]![0].endsWith(`/connectors/browser/hosts?workspace=${WS}&trashed=1`)).toBe(true);
  });

  const cases: [string, string, string, Record<string, string>, unknown, string, number][] = [
    ["@/app/api/connectors/browser/hosts/route", "POST", `/api/connectors/browser/hosts?workspace=${WS}`, {}, { host: "a.example" }, `/connectors/browser/hosts?workspace=${WS}`, 201],
    ["@/app/api/connectors/browser/hosts/[hostId]/route", "DELETE", `/api/connectors/browser/hosts/${ID}`, { hostId: ID }, undefined, `/connectors/browser/hosts/${ID}`, 204],
    ["@/app/api/connectors/browser/hosts/[hostId]/restore/route", "POST", `/api/connectors/browser/hosts/${ID}/restore`, { hostId: ID }, undefined, `/connectors/browser/hosts/${ID}/restore`, 200],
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

describe("browser capture BFF route", () => {
  const load = async () =>
    ((await import("@/app/api/connectors/browser/captures/[captureId]/route")) as { GET: Handler }).GET;

  it("validates the id and needs a session before the backend", async () => {
    const GET = await load();
    const fetchMock = stubBackend();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/connectors/browser/captures/x"), p({ captureId: "../auth" }))).status).toBe(404);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await GET(get(`/api/connectors/browser/captures/${ID}`), p({ captureId: ID }))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("passes a PNG through, uncached and unsniffable", async () => {
    const GET = await load();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = stubBackend(200, PNG, { "content-type": "image/png" });
    const response = await GET(get(`/api/connectors/browser/captures/${ID}`), p({ captureId: ID }));
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toBe("image/png");
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(PNG);
    expect(fetchMock.mock.calls[0]![0].endsWith(`/connectors/browser/captures/${ID}`)).toBe(true);
  });

  it("never passes on anything that is not a PNG", async () => {
    const GET = await load();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(200, new TextEncoder().encode("<html>x</html>"), { "content-type": "image/png" });
    expect((await GET(get(`/api/connectors/browser/captures/${ID}`), p({ captureId: ID }))).status).toBe(502);
    stubBackend(200, { a: 1 }, { "content-type": "application/json" });
    expect((await GET(get(`/api/connectors/browser/captures/${ID}`), p({ captureId: ID }))).status).toBe(502);
    stubBackend(404, { detail: "Not found." }, { "content-type": "application/json" });
    expect((await GET(get(`/api/connectors/browser/captures/${ID}`), p({ captureId: ID }))).status).toBe(404);
  });
});

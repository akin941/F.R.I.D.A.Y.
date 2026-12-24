import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 18 D7 BFF routes: the journey timeline and its item actions, and the
// standing-intent API behind the `/journey` form -- auth before the backend,
// Origin before cookies on mutations, kinds/actions from a closed set and
// ids validated before interpolation; no DELETE route exists.

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

const ID = "11111111-1111-4111-8111-111111111111";
const WS = "22222222-2222-4222-8222-222222222222";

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
    async () => new Response(JSON.stringify(body), { status }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const p = <T extends Record<string, string>>(value: T) => ({ params: Promise.resolve(value) });
type Handler = (r: NextRequest, c: unknown) => Promise<Response>;

beforeEach(() => vi.resetAllMocks());

describe("journey BFF routes", () => {
  it("GET timeline: auth first, only the known params forwarded, workspace a UUID", async () => {
    const { GET } = (await import("@/app/api/journey/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore());
    let fetchMock = stubBackend();
    expect((await GET(get("/api/journey"), p({}))).status).toBe(401);
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/journey?workspace=../x"), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { items: [], next: null });
    await GET(get(`/api/journey?kind=fact&q=api&before=c&workspace=${WS}&x=1`), p({}));
    const url = new URL(fetchMock.mock.calls[0]![0]);
    expect(url.pathname.endsWith("/journey")).toBe(true);
    expect(Object.fromEntries(url.searchParams)).toEqual({
      workspace: WS,
      kind: "fact",
      q: "api",
      before: "c",
    });
  });

  it("GET item: an unknown kind or a bad id never reaches the backend", async () => {
    const { GET } = (await import("@/app/api/journey/[kind]/[itemId]/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    expect((await GET(get("/api/journey/task/x"), p({ kind: "task", itemId: ID }))).status).toBe(404);
    expect((await GET(get("/api/journey/memory/x"), p({ kind: "memory", itemId: "../x" }))).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { id: ID });
    await GET(get(`/api/journey/memory/${ID}`), p({ kind: "memory", itemId: ID }));
    expect(fetchMock.mock.calls[0]![0].endsWith(`/journey/memory/${ID}`)).toBe(true);
  });

  const cases: [string, string, string, Record<string, string>, unknown, string][] = [
    ["@/app/api/journey/[kind]/[itemId]/route", "PATCH", `/api/journey/fact/${ID}`, { kind: "fact", itemId: ID }, { statement: "x" }, `/journey/fact/${ID}`],
    ["@/app/api/journey/[kind]/[itemId]/[action]/route", "POST", `/api/journey/skill/${ID}/forget`, { kind: "skill", itemId: ID, action: "forget" }, undefined, `/journey/skill/${ID}/forget`],
    ["@/app/api/journey/[kind]/[itemId]/[action]/route", "POST", `/api/journey/intent/${ID}/restore`, { kind: "intent", itemId: ID, action: "restore" }, undefined, `/journey/intent/${ID}/restore`],
    ["@/app/api/intents/route", "POST", "/api/intents", {}, { event_kind: "tasks.completed" }, "/intents"],
    ["@/app/api/intents/[intentId]/route", "PATCH", `/api/intents/${ID}`, { intentId: ID }, { label: "x" }, `/intents/${ID}`],
    ["@/app/api/intents/[intentId]/[action]/route", "POST", `/api/intents/${ID}/cancel`, { intentId: ID, action: "cancel" }, undefined, `/intents/${ID}/cancel`],
  ];

  it.each(cases)("%s %s: origin, segments, auth, then forwarded", async (mod, method, path, params, body, backend) => {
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
    fetchMock = stubBackend(200, { id: "x" });
    expect((await handler(mutate(path, method, body), p(params))).status).toBe(200);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url.endsWith(backend)).toBe(true);
    expect(init?.method).toBe(method);
  });

  it("there is no delete route and no unknown action", async () => {
    const item = (await import("@/app/api/journey/[kind]/[itemId]/route")) as Record<string, unknown>;
    expect(item.DELETE).toBeUndefined();
    const action = (await import("@/app/api/journey/[kind]/[itemId]/[action]/route")) as {
      POST: Handler;
    };
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = stubBackend();
    const response = await action.POST(
      mutate(`/api/journey/memory/${ID}/purge`, "POST"),
      p({ kind: "memory", itemId: ID, action: "purge" }),
    );
    expect(response.status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
    const intent = (await import("@/app/api/intents/[intentId]/route")) as Record<string, unknown>;
    expect(intent.DELETE).toBeUndefined();
  });
});

import { beforeEach, describe, expect, it, vi } from "vitest";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { NextRequest } from "next/server";

// Phase 14 branch 4 BFF routes (/api/flows*): auth before the backend,
// Origin before cookies on mutations, ids and the workspace validated
// before interpolation. The webhook ingress is never proxied.

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({
  cookies: () => cookiesMock(),
}));

const ID = "11111111-1111-1111-1111-111111111111";
const V = "33333333-3333-3333-3333-333333333333";
const WS = "22222222-2222-2222-2222-222222222222";

function cookieStore(accessToken?: string) {
  return {
    get: (name: string) =>
      name === "friday_access" && accessToken ? { name, value: accessToken } : undefined,
  };
}

const get = (path: string) => new NextRequest(`http://localhost:3001${path}`, { method: "GET" });

function mutate(path: string, method: string, body?: unknown, headers: Record<string, string> = {}) {
  return new NextRequest(`http://localhost:3001${path}`, {
    method,
    headers: { origin: "http://localhost:3001", "content-type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

function stubBackend(status = 200, body: unknown = { ok: true }) {
  const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
    async () => new Response(status === 204 ? null : JSON.stringify(body), { status }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const p = <T extends Record<string, string>>(value: T) => ({ params: Promise.resolve(value) });
type Handler = (r: NextRequest, c: unknown) => Promise<Response>;

beforeEach(() => {
  vi.resetAllMocks();
});

describe("flows BFF routes", () => {
  it("GET list: 401 without a cookie, workspace required and a UUID", async () => {
    const { GET } = (await import("@/app/api/flows/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore());
    let fetchMock = stubBackend();
    expect((await GET(get(`/api/flows?workspace=${WS}`), p({}))).status).toBe(401);
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/flows"), p({}))).status).toBe(400);
    expect((await GET(get("/api/flows?workspace=nope"), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { flows: [] });
    expect((await GET(get(`/api/flows?workspace=${WS}&x=1`), p({}))).status).toBe(200);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url.endsWith(`/flows?workspace=${WS}`)).toBe(true);
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer token");
  });

  const gets: [string, string, Record<string, string>, string][] = [
    ["@/app/api/flows/[flowId]/route", `/api/flows/${ID}`, { flowId: ID }, `/flows/${ID}`],
    ["@/app/api/flows/[flowId]/versions/route", `/api/flows/${ID}/versions`, { flowId: ID }, `/flows/${ID}/versions`],
    ["@/app/api/flows/[flowId]/runs/route", `/api/flows/${ID}/runs`, { flowId: ID }, `/flows/${ID}/runs`],
    [
      "@/app/api/flows/[flowId]/versions/[versionId]/review/route",
      `/api/flows/${ID}/versions/${V}/review`,
      { flowId: ID, versionId: V },
      `/flows/${ID}/versions/${V}/review`,
    ],
    ["@/app/api/flows/runs/[runId]/route", `/api/flows/runs/${ID}`, { runId: ID }, `/flows/runs/${ID}`],
  ];

  it("GET trash: workspace required and a UUID, forwarded", async () => {
    const { GET } = (await import("@/app/api/flows/trash/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    expect((await GET(get("/api/flows/trash"), p({}))).status).toBe(400);
    expect((await GET(get("/api/flows/trash?workspace=x"), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { flows: [] });
    expect((await GET(get(`/api/flows/trash?workspace=${WS}`), p({}))).status).toBe(200);
    expect(fetchMock.mock.calls[0]![0].endsWith(`/flows/trash?workspace=${WS}`)).toBe(true);
  });

  it("GET event-kinds: workspace required and a UUID, forwarded", async () => {
    const { GET } = (await import("@/app/api/flows/event-kinds/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    expect((await GET(get("/api/flows/event-kinds"), p({}))).status).toBe(400);
    expect((await GET(get("/api/flows/event-kinds?workspace=x"), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { kinds: [] });
    expect((await GET(get(`/api/flows/event-kinds?workspace=${WS}`), p({}))).status).toBe(200);
    expect(fetchMock.mock.calls[0]![0].endsWith(`/flows/event-kinds?workspace=${WS}`)).toBe(true);
  });

  it("GET subflow-targets: session required, workspace a UUID, forwarded only there", async () => {
    const { GET } = (await import("@/app/api/flows/subflow-targets/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore());
    let fetchMock = stubBackend();
    expect((await GET(get(`/api/flows/subflow-targets?workspace=${WS}`), p({}))).status).toBe(401);
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/flows/subflow-targets"), p({}))).status).toBe(400);
    expect((await GET(get("/api/flows/subflow-targets?workspace=x"), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { targets: [] });
    const response = await GET(get(`/api/flows/subflow-targets?workspace=${WS}&flow=${ID}`), p({}));
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ targets: [] });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url.endsWith(`/api/v1/flows/subflow-targets?workspace=${WS}`)).toBe(true);
    expect(init?.method ?? "GET").toBe("GET");
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer token");
  });

  it.each(gets)("%s GET: non-UUID ids 404, then forwarded", async (mod, path, params, backend) => {
    const { GET } = (await import(mod)) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    for (const key of Object.keys(params)) {
      expect((await GET(get(path), p({ ...params, [key]: "../x" }))).status).toBe(404);
    }
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, {});
    expect((await GET(get(path), p(params))).status).toBe(200);
    expect(fetchMock.mock.calls[0]![0].endsWith(backend)).toBe(true);
  });

  const mutations: [string, string, string, Record<string, string>, unknown, string, number][] = [
    ["@/app/api/flows/route", "POST", `/api/flows?workspace=${WS}`, {}, { name: "a" }, `/flows?workspace=${WS}`, 201],
    ["@/app/api/flows/draft/route", "POST", `/api/flows/draft?workspace=${WS}`, {}, { request: "a" }, `/flows/draft?workspace=${WS}`, 200],
    ["@/app/api/flows/[flowId]/route", "PATCH", `/api/flows/${ID}`, { flowId: ID }, { enabled: false }, `/flows/${ID}`, 200],
    ["@/app/api/flows/[flowId]/versions/route", "POST", `/api/flows/${ID}/versions`, { flowId: ID }, { definition: {} }, `/flows/${ID}/versions`, 201],
    ["@/app/api/flows/[flowId]/runs/route", "POST", `/api/flows/${ID}/runs`, { flowId: ID }, {}, `/flows/${ID}/runs`, 202],
    [
      "@/app/api/flows/[flowId]/versions/[versionId]/approve/route",
      "POST",
      `/api/flows/${ID}/versions/${V}/approve`,
      { flowId: ID, versionId: V },
      { sha256: "a", allowlist_hash: "b" },
      `/flows/${ID}/versions/${V}/approve`,
      200,
    ],
    [
      "@/app/api/flows/[flowId]/versions/[versionId]/retire/route",
      "POST",
      `/api/flows/${ID}/versions/${V}/retire`,
      { flowId: ID, versionId: V },
      undefined,
      `/flows/${ID}/versions/${V}/retire`,
      200,
    ],
    ["@/app/api/flows/runs/[runId]/cancel/route", "POST", `/api/flows/runs/${ID}/cancel`, { runId: ID }, undefined, `/flows/runs/${ID}/cancel`, 200],
    ["@/app/api/flows/[flowId]/webhook-secret/route", "POST", `/api/flows/${ID}/webhook-secret`, { flowId: ID }, undefined, `/flows/${ID}/webhook-secret`, 201],
    ["@/app/api/flows/[flowId]/route", "DELETE", `/api/flows/${ID}`, { flowId: ID }, undefined, `/flows/${ID}`, 204],
    ["@/app/api/flows/[flowId]/restore/route", "POST", `/api/flows/${ID}/restore`, { flowId: ID }, undefined, `/flows/${ID}/restore`, 200],
    ["@/app/api/flows/[flowId]/poll/reset/route", "POST", `/api/flows/${ID}/poll/reset`, { flowId: ID }, undefined, `/flows/${ID}/poll/reset`, 200],
    ["@/app/api/flows/[flowId]/webhook-secret/route", "DELETE", `/api/flows/${ID}/webhook-secret`, { flowId: ID }, undefined, `/flows/${ID}/webhook-secret`, 204],
  ];

  it.each(mutations)("%s %s: cross-origin refused, bad ids 404, then forwarded", async (mod, method, path, params, body, backend, status) => {
    const handler = ((await import(mod)) as Record<string, Handler>)[method]!;
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    const foreign = await handler(mutate(path, method, body, { origin: "https://evil.example" }), p(params));
    expect(foreign.status).toBe(403);
    for (const key of Object.keys(params)) {
      expect((await handler(mutate(path, method, body), p({ ...params, [key]: "nope" }))).status).toBe(404);
    }
    expect(fetchMock).not.toHaveBeenCalled();

    cookiesMock.mockResolvedValue(cookieStore());
    expect((await handler(mutate(path, method, body), p(params))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();

    cookiesMock.mockResolvedValue(cookieStore("token"));
    fetchMock = stubBackend(status, { id: "x" });
    const response = await handler(mutate(path, method, body), p(params));
    expect(response.status).toBe(status);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url.endsWith(backend)).toBe(true);
    expect(init?.method).toBe(method);
  });

  it("POST create requires a workspace UUID before the backend", async () => {
    const { POST } = (await import("@/app/api/flows/route")) as { POST: Handler };
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = stubBackend();
    expect((await POST(mutate("/api/flows", "POST", {}), p({}))).status).toBe(400);
    expect((await POST(mutate("/api/flows?workspace=x", "POST", {}), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("the webhook ingress has no BFF route", () => {
    expect(existsSync(join(__dirname, "hooks"))).toBe(false);
  });
});

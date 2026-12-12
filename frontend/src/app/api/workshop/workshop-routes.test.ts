import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 7 D7/D12 BFF routes: every read needs a session (401 forwarded
// before the backend), ids and version numbers are validated before they
// reach a backend path, mutations check Origin before cookies, `POST calls`
// forwards its 202 body, the mesh passes through as JSON, and the downloads
// stream through with the backend's headers only when they are the
// expected ones (never HTML, never a filename built from a title).

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

const ID = "11111111-1111-1111-1111-111111111111";
const WS = "22222222-2222-2222-2222-222222222222";

const cookieStore = (token?: string) => ({
  get: (name: string) =>
    name === "friday_access" && token ? { name, value: token } : undefined,
});
const get = (path: string) =>
  new NextRequest(`http://localhost:3001${path}`, { method: "GET" });
const send = (
  path: string,
  method: string,
  body?: unknown,
  origin = "http://localhost:3001",
) =>
  new NextRequest(`http://localhost:3001${path}`, {
    method,
    headers: { origin, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
function stubBackend(
  status = 200,
  body: unknown = {},
  headers: Record<string, string> = {},
) {
  const fetchMock = vi.fn<
    (input: string, init?: RequestInit) => Promise<Response>
  >(
    async () =>
      new Response(
        body instanceof Uint8Array
          ? (body as Uint8Array<ArrayBuffer>)
          : typeof body === "string"
            ? body
            : JSON.stringify(body),
        { status, headers: { "content-type": "application/json", ...headers } },
      ),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const p = <T extends Record<string, string>>(value: T) => ({
  params: Promise.resolve(value),
});
type Handler = (r: NextRequest, c: unknown) => Promise<Response>;
type Loader = () => Promise<unknown>;
// Literal imports only (the Workshop drill scans this file too).
const load = async (mod: Loader, method: string) =>
  ((await mod()) as Record<string, Handler>)[method]!;

beforeEach(() => vi.resetAllMocks());

const READS: [Loader, string, Record<string, string>, string][] = [
  [
    () => import("@/app/api/workshop/status/route"),
    "/api/workshop/status",
    {},
    "/workshop/status",
  ],
  [
    () => import("@/app/api/workshop/builds/route"),
    "/api/workshop/builds",
    {},
    "/workshop/builds",
  ],
  [
    () => import("@/app/api/workshop/builds/trash/route"),
    "/api/workshop/builds/trash",
    {},
    "/workshop/builds/trash",
  ],
  [
    () => import("@/app/api/workshop/builds/[buildId]/route"),
    `/api/workshop/builds/${ID}`,
    { buildId: ID },
    `/workshop/builds/${ID}`,
  ],
  [
    () => import("@/app/api/workshop/builds/[buildId]/versions/route"),
    `/api/workshop/builds/${ID}/versions`,
    { buildId: ID },
    `/workshop/builds/${ID}/versions`,
  ],
  [
    () => import("@/app/api/workshop/builds/[buildId]/versions/[number]/route"),
    `/api/workshop/builds/${ID}/versions/3`,
    { buildId: ID, number: "3" },
    `/workshop/builds/${ID}/versions/3`,
  ],
  [
    () => import("@/app/api/workshop/builds/[buildId]/receipt/route"),
    `/api/workshop/builds/${ID}/receipt`,
    { buildId: ID },
    `/workshop/builds/${ID}/receipt`,
  ],
  [
    () => import("@/app/api/workshop/calls/[callId]/route"),
    `/api/workshop/calls/${ID}`,
    { callId: ID },
    `/workshop/calls/${ID}`,
  ],
  [
    () =>
      import("@/app/api/workshop/builds/[buildId]/versions/[number]/mesh/route"),
    `/api/workshop/builds/${ID}/versions/3/mesh`,
    { buildId: ID, number: "3" },
    `/workshop/builds/${ID}/versions/3/mesh`,
  ],
  // Phase 7b D4: the voice drafts.
  [
    () => import("@/app/api/workshop/drafts/route"),
    "/api/workshop/drafts",
    {},
    "/workshop/drafts",
  ],
  [
    () => import("@/app/api/workshop/drafts/[draftId]/route"),
    `/api/workshop/drafts/${ID}`,
    { draftId: ID },
    `/workshop/drafts/${ID}`,
  ],
];

describe("Workshop reads", () => {
  it.each(
    READS.map(
      ([mod, path, params, backend]) => [path, mod, params, backend] as const,
    ),
  )(
    "GET %s: 401 without a session, then forwarded",
    async (path, mod, params, backend) => {
      const GET = await load(mod, "GET");
      cookiesMock.mockResolvedValue(cookieStore());
      let fetchMock = stubBackend();
      expect((await GET(get(path), p(params))).status).toBe(401);
      expect(fetchMock).not.toHaveBeenCalled();
      cookiesMock.mockResolvedValue(cookieStore("token"));
      fetchMock = stubBackend(200, { ok: true });
      const response = await GET(get(path), p(params));
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ ok: true });
      expect(fetchMock.mock.calls[0]![0].endsWith(backend)).toBe(true);
      expect(
        (fetchMock.mock.calls[0]![1]!.headers as Record<string, string>)
          .Authorization,
      ).toBe("Bearer token");
    },
  );

  it.each(
    READS.filter(([, , params]) => Object.keys(params).length > 0).map(
      ([mod, path, params]) => [path, mod, params] as const,
    ),
  )(
    "GET %s: validates its path segments before the backend",
    async (path, mod, params) => {
      const GET = await load(mod, "GET");
      cookiesMock.mockResolvedValue(cookieStore("token"));
      const fetchMock = stubBackend();
      const bad = Object.fromEntries(
        Object.keys(params).map((key) => [
          key,
          key === "number" ? "0" : "../auth",
        ]),
      );
      expect((await GET(get(path), p(bad))).status).toBe(404);
      if ("number" in params) {
        for (const number of ["-1", "1.5", "abc", "01", "9999999"]) {
          expect((await GET(get(path), p({ ...params, number }))).status).toBe(
            404,
          );
        }
      }
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it("forwards the pack-off 404 of the status probe as-is", async () => {
    const GET = await load(
      () => import("@/app/api/workshop/status/route"),
      "GET",
    );
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(404, { detail: "Not found." });
    expect((await GET(get("/api/workshop/status"), p({}))).status).toBe(404);
  });

  it("forwards only the allowed list query parameters, the workspace a UUID", async () => {
    const GET = await load(
      () => import("@/app/api/workshop/builds/route"),
      "GET",
    );
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    expect(
      (await GET(get("/api/workshop/builds?workspace=x"), p({}))).status,
    ).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { builds: [] });
    await GET(
      get(`/api/workshop/builds?workspace=${WS}&shelf=1&page=2&evil=1`),
      p({}),
    );
    expect(
      fetchMock.mock.calls[0]![0].endsWith(
        `/workshop/builds?workspace=${WS}&shelf=1&page=2`,
      ),
    ).toBe(true);
  });

  it("passes the mesh body through with the backend's immutable cache header, JSON only", async () => {
    const GET = await load(
      () =>
        import("@/app/api/workshop/builds/[buildId]/versions/[number]/mesh/route"),
      "GET",
    );
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(200, '{"parts":[]}', {
      "cache-control": "private, max-age=31536000, immutable",
    });
    const response = await GET(get("/x"), p({ buildId: ID, number: "1" }));
    expect(await response.text()).toBe('{"parts":[]}');
    expect(response.headers.get("cache-control")).toBe(
      "private, max-age=31536000, immutable",
    );
    expect(response.headers.get("content-type")).toBe("application/json");
    stubBackend(200, "<html></html>", { "content-type": "text/html" });
    expect((await GET(get("/x"), p({ buildId: ID, number: "1" }))).status).toBe(
      502,
    );
  });
});

describe("Workshop mutations", () => {
  const MUTATIONS: [
    Loader,
    string,
    string,
    Record<string, string>,
    unknown,
    string,
  ][] = [
    [
      () => import("@/app/api/workshop/builds/[buildId]/route"),
      "PATCH",
      `/api/workshop/builds/${ID}`,
      { buildId: ID },
      { on_shelf: true },
      `/workshop/builds/${ID}`,
    ],
    [
      () => import("@/app/api/workshop/builds/[buildId]/trash/route"),
      "POST",
      "/x",
      { buildId: ID },
      undefined,
      `/workshop/builds/${ID}/trash`,
    ],
    [
      () => import("@/app/api/workshop/builds/[buildId]/restore/route"),
      "POST",
      "/x",
      { buildId: ID },
      undefined,
      `/workshop/builds/${ID}/restore`,
    ],
    [
      () =>
        import("@/app/api/workshop/builds/[buildId]/versions/[number]/revert/route"),
      "POST",
      "/x",
      { buildId: ID, number: "2" },
      undefined,
      `/workshop/builds/${ID}/versions/2/revert`,
    ],
    // Phase 7b D4: dismiss a voice draft (no body).
    [
      () => import("@/app/api/workshop/drafts/[draftId]/dismiss/route"),
      "POST",
      "/x",
      { draftId: ID },
      undefined,
      `/workshop/drafts/${ID}/dismiss`,
    ],
  ];

  it.each(
    MUTATIONS.map(
      ([mod, method, path, params, body, backend]) =>
        [method, backend, mod, path, params, body] as const,
    ),
  )(
    "%s %s: origin, ids, auth, then forwarded",
    async (method, backend, mod, path, params, body) => {
      const handler = await load(mod, method);
      cookiesMock.mockResolvedValue(cookieStore("token"));
      let fetchMock = stubBackend();
      expect(
        (
          await handler(
            send(path, method, body, "https://evil.example"),
            p(params),
          )
        ).status,
      ).toBe(403);
      const bad = Object.fromEntries(
        Object.keys(params).map((key) => [key, "../x"]),
      );
      expect((await handler(send(path, method, body), p(bad))).status).toBe(
        404,
      );
      cookiesMock.mockResolvedValue(cookieStore());
      expect((await handler(send(path, method, body), p(params))).status).toBe(
        401,
      );
      expect(fetchMock).not.toHaveBeenCalled();
      cookiesMock.mockResolvedValue(cookieStore("token"));
      fetchMock = stubBackend(201, { id: ID });
      expect((await handler(send(path, method, body), p(params))).status).toBe(
        201,
      );
      const [url, init] = fetchMock.mock.calls[0]!;
      expect(url.endsWith(backend)).toBe(true);
      expect(init?.method).toBe(method);
      expect(
        init?.body === undefined ? undefined : JSON.parse(init.body as string),
      ).toEqual(body);
    },
  );

  it("POST calls forwards the 202 {call} body and the workspace", async () => {
    const POST = await load(
      () => import("@/app/api/workshop/calls/route"),
      "POST",
    );
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    const body = { text: "bir dişli", mode: "auto" };
    expect(
      (
        await POST(
          send("/api/workshop/calls", "POST", body, "https://evil.example"),
          p({}),
        )
      ).status,
    ).toBe(403);
    expect(
      (
        await POST(
          send("/api/workshop/calls?workspace=nope", "POST", body),
          p({}),
        )
      ).status,
    ).toBe(400);
    cookiesMock.mockResolvedValue(cookieStore());
    expect(
      (await POST(send("/api/workshop/calls", "POST", body), p({}))).status,
    ).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    fetchMock = stubBackend(202, { call: { id: ID, status: "pending" } });
    const response = await POST(
      send(`/api/workshop/calls?workspace=${WS}`, "POST", body),
      p({}),
    );
    expect(response.status).toBe(202);
    expect(await response.json()).toEqual({
      call: { id: ID, status: "pending" },
    });
    expect(
      fetchMock.mock.calls[0]![0].endsWith(`/workshop/calls?workspace=${WS}`),
    ).toBe(true);
    expect(JSON.parse(fetchMock.mock.calls[0]![1]!.body as string)).toEqual(
      body,
    );
  });

  it("POST calls forwards a cap refusal with its code", async () => {
    const POST = await load(
      () => import("@/app/api/workshop/calls/route"),
      "POST",
    );
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(409, { detail: "busy", code: "workshop_busy" });
    const response = await POST(
      send("/api/workshop/calls", "POST", { text: "x", mode: "new" }),
      p({}),
    );
    expect(response.status).toBe(409);
    expect((await response.json()).code).toBe("workshop_busy");
  });
});

describe("Workshop downloads", () => {
  const STL = new Uint8Array([70, 114, 105, 100, 97, 121, 0, 0, 1, 2, 3]);
  const routes = [
    [
      "stl",
      () =>
        import("@/app/api/workshop/builds/[buildId]/versions/[number]/export.stl/route"),
      "model/stl",
    ],
    [
      "json",
      () =>
        import("@/app/api/workshop/builds/[buildId]/versions/[number]/export.json/route"),
      "application/json; charset=utf-8",
    ],
  ] as const;

  it.each(routes)(
    "%s: streams the backend's bytes with its attachment headers",
    async (ext, mod, type) => {
      const GET = await load(mod, "GET");
      cookiesMock.mockResolvedValue(cookieStore());
      expect(
        (await GET(get("/x"), p({ buildId: ID, number: "4" }))).status,
      ).toBe(401);
      cookiesMock.mockResolvedValue(cookieStore("token"));
      expect(
        (await GET(get("/x"), p({ buildId: "../x", number: "4" }))).status,
      ).toBe(404);
      const disposition = `attachment; filename="workshop-11111111-v4.${ext}"`;
      const fetchMock = stubBackend(200, STL, {
        "content-type": type,
        "content-disposition": disposition,
        "content-length": String(STL.length),
      });
      const response = await GET(get("/x"), p({ buildId: ID, number: "4" }));
      expect(response.status).toBe(200);
      expect(new Uint8Array(await response.arrayBuffer())).toEqual(STL);
      expect(response.headers.get("content-disposition")).toBe(disposition);
      expect(response.headers.get("content-type")).toBe(type);
      expect(response.headers.get("x-content-type-options")).toBe("nosniff");
      expect(
        fetchMock.mock.calls[0]![0].endsWith(
          `/workshop/builds/${ID}/versions/4/export.${ext}`,
        ),
      ).toBe(true);
    },
  );

  it.each(routes)(
    "%s: anything but the expected type and filename is a 502",
    async (ext, mod, type) => {
      const GET = await load(mod, "GET");
      cookiesMock.mockResolvedValue(cookieStore("token"));
      stubBackend(200, "<script>x</script>", {
        "content-type": "text/html",
        "content-disposition": `attachment; filename="workshop-11111111-v4.${ext}"`,
      });
      expect(
        (await GET(get("/x"), p({ buildId: ID, number: "4" }))).status,
      ).toBe(502);
      stubBackend(200, STL, {
        "content-type": type,
        "content-disposition": 'attachment; filename="<img src=x>.html"',
      });
      expect(
        (await GET(get("/x"), p({ buildId: ID, number: "4" }))).status,
      ).toBe(502);
      stubBackend(200, STL, {
        "content-type": type,
        "content-disposition": "inline",
      });
      expect(
        (await GET(get("/x"), p({ buildId: ID, number: "4" }))).status,
      ).toBe(502);
    },
  );

  it("forwards a backend 404 (another workspace's or a trashed build)", async () => {
    const GET = await load(routes[0][1], "GET");
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(404, { detail: "Not found." });
    expect((await GET(get("/x"), p({ buildId: ID, number: "4" }))).status).toBe(
      404,
    );
  });
});

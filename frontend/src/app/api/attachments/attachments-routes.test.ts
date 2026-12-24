// @vitest-environment node
import { createServer, type IncomingHttpHeaders, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 22 D15: the attachment BFF routes. Node environment: the upload route
// parses and rebuilds a real multipart body, and one test sends it to a real
// HTTP server.

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

function cookieStore(accessToken?: string) {
  return {
    get: (name: string) =>
      name === "friday_access" && accessToken ? { name, value: accessToken } : undefined,
  };
}

const WS = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
const ORIGIN = "http://localhost:3001";
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13]);

type FetchMock = (input: string, init?: RequestInit) => Promise<Response>;

function stubFetch(answer: () => Response) {
  const fetchMock = vi.fn<FetchMock>(async () => answer());
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function form(entries: [string, string | File][] = [["file", new File(["# Not"], "Çizim notu.md", { type: "text/markdown" })]]) {
  const data = new FormData();
  for (const [name, value] of entries) data.append(name, value);
  return data;
}

function upload(body: BodyInit = form(), headers: Record<string, string> = {}, query = `?workspace=${WS}`) {
  return new NextRequest(`${ORIGIN}/api/attachments${query}`, {
    method: "POST",
    headers: { origin: ORIGIN, ...headers },
    body,
  });
}

const params = (attachmentId: string) => ({ params: Promise.resolve({ attachmentId }) });

beforeEach(() => {
  vi.resetAllMocks();
  cookiesMock.mockResolvedValue(cookieStore("token"));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe("POST /api/attachments", () => {
  it("refuses a foreign origin, another body type, a bad workspace and no session before the backend", async () => {
    const fetchMock = stubFetch(() => new Response("{}"));
    const { POST } = await import("@/app/api/attachments/route");
    expect((await POST(upload(form(), { origin: "https://evil.example" }))).status).toBe(403);
    expect((await POST(upload("{}", { "content-type": "application/json" }))).status).toBe(403);
    expect((await POST(upload(form(), {}, ""))).status).toBe(400);
    expect((await POST(upload(form(), {}, "?workspace=../x"))).status).toBe(400);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await POST(upload())).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards the one file with its name and type, and nothing else of the request", async () => {
    const fetchMock = stubFetch(() => new Response(JSON.stringify({ id: ID }), { status: 201 }));
    const { POST } = await import("@/app/api/attachments/route");
    const response = await POST(
      upload(form(), { "x-forwarded-for": "203.0.113.9", cookie: "a=b", "x-other": "1" }),
    );
    expect(response.status).toBe(201);
    expect(await response.json()).toEqual({ id: ID });
    expect(response.headers.get("cache-control")).toBe("no-store");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toMatch(new RegExp(`/api/v1/attachments\\?workspace=${WS}$`));
    expect(init!.headers).toEqual({ Accept: "application/json", Authorization: "Bearer token" });
    const sent = [...(init!.body as FormData).entries()];
    expect(sent).toHaveLength(1);
    const file = sent[0]![1] as File;
    expect([sent[0]![0], file.name, file.type]).toEqual(["file", "Çizim notu.md", "text/markdown"]);
    expect(await file.text()).toBe("# Not");
  });

  it.each([
    ["two files", [["file", new File(["a"], "a.txt")], ["file", new File(["b"], "b.txt")]]],
    ["an extra field", [["file", new File(["a"], "a.txt")], ["workspace", "other"]]],
    ["another part name", [["image", new File(["a"], "a.txt")]]],
    ["text instead of a file", [["file", "text"]]],
    ["no part", []],
  ] as [string, [string, string | File][]][])("refuses %s", async (_name, entries) => {
    const fetchMock = stubFetch(() => new Response("{}"));
    const { POST } = await import("@/app/api/attachments/route");
    expect((await POST(upload(form(entries)))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("refuses a body that is not multipart after all", async () => {
    const fetchMock = stubFetch(() => new Response("{}"));
    const { POST } = await import("@/app/api/attachments/route");
    const response = await POST(
      upload("not a form", { "content-type": "multipart/form-data; boundary=x" }),
    );
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("answers 413 for a declared and for a streamed oversize body", async () => {
    const fetchMock = stubFetch(() => new Response("{}"));
    const { POST } = await import("@/app/api/attachments/route");
    const { MAX_ATTACHMENT_UPLOAD_BYTES } = await import("@/lib/attachments/bff");
    const declared = await POST(
      upload(form(), { "content-length": String(MAX_ATTACHMENT_UPLOAD_BYTES + 1) }),
    );
    expect(declared.status).toBe(413);
    expect((await declared.json()).code).toBe("attachment_too_large");

    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array(MAX_ATTACHMENT_UPLOAD_BYTES));
        controller.enqueue(new Uint8Array(1));
        controller.close();
      },
    });
    const streamed = new NextRequest(`${ORIGIN}/api/attachments?workspace=${WS}`, {
      method: "POST",
      headers: { origin: ORIGIN, "content-type": "multipart/form-data; boundary=x" },
      body,
      duplex: "half",
    } as ConstructorParameters<typeof NextRequest>[1]);
    const response = await POST(streamed);
    expect(response.status).toBe(413);
    expect((await response.json()).code).toBe("attachment_too_large");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("holds each kind to its own ceiling", async () => {
    const { MAX_OTHER_BYTES, MAX_PDF_BYTES } = await import("@/lib/attachments/bff");
    const fetchMock = stubFetch(() => new Response("{}", { status: 201 }));
    const { POST } = await import("@/app/api/attachments/route");
    const send = async (name: string, bytes: number) =>
      (await POST(upload(form([["file", new File([new Uint8Array(bytes)], name)]])))).status;
    expect(await send("a.PDF", MAX_PDF_BYTES)).toBe(201);
    expect(await send("a.png", MAX_OTHER_BYTES)).toBe(201);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(await send("a.pdf", MAX_PDF_BYTES + 1)).toBe(413);
    expect(await send("a.png", MAX_OTHER_BYTES + 1)).toBe(413);
    expect(await send("a.pdf.txt", MAX_OTHER_BYTES + 1)).toBe(413);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it.each([
    [415, { code: "attachment_unsupported_type" }],
    [400, { code: "attachment_invalid", reason: "not_utf8" }],
    [429, { code: "attachment_daily_cap" }],
    [409, { code: "attachment_storage_full" }],
    [404, { code: "attachments_disabled" }],
  ])("passes the backend's %i through", async (status, body) => {
    stubFetch(() => new Response(JSON.stringify(body), { status }));
    const { POST } = await import("@/app/api/attachments/route");
    const response = await POST(upload());
    expect(response.status).toBe(status);
    expect(await response.json()).toEqual(body);
  });

  it("logs nothing about the file", async () => {
    stubFetch(() => new Response("{}", { status: 500 }));
    const spies = (["log", "info", "warn", "error"] as const).map((level) =>
      vi.spyOn(console, level).mockImplementation(() => undefined),
    );
    const { POST } = await import("@/app/api/attachments/route");
    expect((await POST(upload())).status).toBe(500);
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  });

  describe("against a real HTTP server", () => {
    let server: Server;
    let seen: { headers: IncomingHttpHeaders; body: Buffer } | null;

    beforeEach(async () => {
      seen = null;
      server = createServer((request, response) => {
        const chunks: Buffer[] = [];
        request.on("data", (chunk: Buffer) => chunks.push(chunk));
        request.on("end", () => {
          seen = { headers: request.headers, body: Buffer.concat(chunks) };
          response.writeHead(201, { "Content-Type": "application/json" });
          response.end("{}");
        });
      });
      await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
      vi.stubEnv("BACKEND_API_URL", `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/v1`);
      vi.resetModules();
    });

    afterEach(async () => {
      server.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
    });

    it("sends a Content-Length and no chunked body, also when the browser's was chunked", async () => {
      const { POST } = await import("@/app/api/attachments/route");
      // A large file, re-sent from a stream: no length is known up front.
      const original = new Response(
        form([["file", new File([new Uint8Array(3_000_000)], "büyük.png", { type: "image/png" })]]),
      );
      const request = new NextRequest(`${ORIGIN}/api/attachments?workspace=${WS}`, {
        method: "POST",
        headers: { origin: ORIGIN, "content-type": original.headers.get("content-type")! },
        body: original.body,
        duplex: "half",
      } as ConstructorParameters<typeof NextRequest>[1]);
      expect((await POST(request)).status).toBe(201);
      expect(seen!.headers["transfer-encoding"]).toBeUndefined();
      expect(Number(seen!.headers["content-length"])).toBe(seen!.body.length);
      expect(seen!.body.length).toBeGreaterThan(3_000_000);
      expect(seen!.headers["content-type"]).toMatch(/^multipart\/form-data; boundary=/);
      expect(seen!.body.subarray(0, 400).toString("utf8")).toContain('filename="büyük.png"');
    });
  });
});

describe("the reads", () => {
  it("status and trash forward the named query only", async () => {
    const fetchMock = stubFetch(() => new Response("{}", { status: 200 }));
    const status = await import("@/app/api/attachments/status/route");
    const trash = await import("@/app/api/attachments/trash/route");
    const get = (path: string) => new NextRequest(`${ORIGIN}/api/attachments/${path}`);
    await status.GET(get(`status?workspace=${WS}&personal_data=true&x=1`));
    await status.GET(get(`status?workspace=${WS}`));
    await trash.GET(get(`trash?workspace=${WS}&page=2&x=1`));
    const live = await import("@/app/api/attachments/route");
    await live.GET(new NextRequest(`${ORIGIN}/api/attachments?workspace=${WS}&page=3&x=1`));
    expect(fetchMock.mock.calls.map(([url]) => url.replace(/^.*\/api\/v1/, ""))).toEqual([
      `/attachments/status?workspace=${WS}&personal_data=true`,
      `/attachments/status?workspace=${WS}`,
      `/attachments/trash?workspace=${WS}&page=2`,
      `/attachments?workspace=${WS}&page=3`,
    ]);
    expect((await status.GET(get("status"))).status).toBe(400);
    expect((await trash.GET(get("trash?workspace=bad"))).status).toBe(400);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await status.GET(get(`status?workspace=${WS}`))).status).toBe(401);
    expect((await live.GET(new NextRequest(`${ORIGIN}/api/attachments?workspace=${WS}`))).status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("serves a picture only when its bytes are the declared PNG or JPEG", async () => {
    const { GET } = await import("@/app/api/attachments/[attachmentId]/image/route");
    const get = (id = ID, query = `?workspace=${WS}`) =>
      GET(new NextRequest(`${ORIGIN}/api/attachments/${id}/image${query}`), params(id));
    const image = (bytes: BodyInit, type: string) => () =>
      new Response(bytes, { status: 200, headers: { "Content-Type": type } });

    const fetchMock = stubFetch(image(PNG, "image/png"));
    const response = await get();
    expect(response.status).toBe(200);
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(PNG);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("content-security-policy")).toBe("default-src 'none'; sandbox");
    expect(fetchMock.mock.calls[0]![0]).toMatch(new RegExp(`/attachments/${ID}/image\\?workspace=${WS}$`));

    stubFetch(image("<script>alert(1)</script>", "image/png"));
    expect((await get()).status).toBe(502);
    stubFetch(image("<svg/>", "image/svg+xml"));
    expect((await get()).status).toBe(502);
    stubFetch(() => new Response(JSON.stringify({ code: "attachment_not_found" }), { status: 404 }));
    expect((await get()).status).toBe(404);

    const none = stubFetch(image(PNG, "image/png"));
    expect((await get("..%2Fusers")).status).toBe(404);
    expect((await get(ID, "")).status).toBe(400);
    expect(none).not.toHaveBeenCalled();
  });
});

describe("to the knowledge base", () => {
  const body = { title: "Kombi", sensitivity: "normal", confirm_cloud: true };
  const send = async (id = ID, init: { origin?: string; type?: string; query?: string; body?: string } = {}) => {
    const { POST } = await import("@/app/api/attachments/[attachmentId]/to-knowledge/route");
    const request = new NextRequest(
      `${ORIGIN}/api/attachments/${id}/to-knowledge${init.query ?? `?workspace=${WS}`}`,
      {
        method: "POST",
        headers: { origin: init.origin ?? ORIGIN, "content-type": init.type ?? "application/json" },
        body: init.body ?? JSON.stringify(body),
      },
    );
    return POST(request, params(id));
  };

  it("checks the origin, type, id, workspace, body and session before the backend", async () => {
    const fetchMock = stubFetch(() => new Response("{}"));
    expect((await send(ID, { origin: "https://evil.example" })).status).toBe(403);
    expect((await send(ID, { type: "text/plain" })).status).toBe(403);
    expect((await send("x")).status).toBe(404);
    expect((await send(ID, { query: "" })).status).toBe(400);
    expect((await send(ID, { query: "?workspace=../x" })).status).toBe(400);
    expect((await send(ID, { body: "{" })).status).toBe(400);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await send()).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards the choice as it is and passes the answer through", async () => {
    const fetchMock = stubFetch(() => new Response(JSON.stringify({ document_id: ID }), { status: 201 }));
    const response = await send();
    expect([response.status, await response.json()]).toEqual([201, { document_id: ID }]);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toMatch(new RegExp(`/attachments/${ID}/to-knowledge\\?workspace=${WS}$`));
    expect(init!.method).toBe("POST");
    expect(JSON.parse(init!.body as string)).toEqual(body);

    stubFetch(
      () => new Response(JSON.stringify({ code: "attachment_cloud_confirm_required" }), { status: 409 }),
    );
    const refused = await send();
    expect([refused.status, (await refused.json()).code]).toEqual([
      409,
      "attachment_cloud_confirm_required",
    ]);
  });
});

describe("trash and restore", () => {
  it("check the origin and the id, then forward without a body", async () => {
    const { DELETE } = await import("@/app/api/attachments/[attachmentId]/route");
    const { POST } = await import("@/app/api/attachments/[attachmentId]/restore/route");
    const request = (method: string, id = ID, origin = ORIGIN, query = `?workspace=${WS}`) =>
      new NextRequest(`${ORIGIN}/api/attachments/${id}${query}`, {
        method,
        headers: { origin, "content-type": "application/json" },
      });
    const none = stubFetch(() => new Response(null, { status: 204 }));
    expect((await DELETE(request("DELETE", ID, "https://evil.example"), params(ID))).status).toBe(403);
    expect((await POST(request("POST", ID, "https://evil.example"), params(ID))).status).toBe(403);
    expect((await DELETE(request("DELETE", "x"), params("x"))).status).toBe(404);
    expect((await POST(request("POST", "x"), params("x"))).status).toBe(404);
    expect((await DELETE(request("DELETE", ID, ORIGIN, ""), params(ID))).status).toBe(400);
    expect(none).not.toHaveBeenCalled();

    expect((await DELETE(request("DELETE"), params(ID))).status).toBe(204);
    const restored = stubFetch(() => new Response(JSON.stringify({ id: ID }), { status: 200 }));
    expect(await (await POST(request("POST"), params(ID))).json()).toEqual({ id: ID });
    expect(none.mock.calls[0]![0]).toMatch(new RegExp(`/attachments/${ID}\\?workspace=${WS}$`));
    expect(none.mock.calls[0]![1]!.method).toBe("DELETE");
    expect(restored.mock.calls[0]![0]).toMatch(
      new RegExp(`/attachments/${ID}/restore\\?workspace=${WS}$`),
    );
    expect(restored.mock.calls[0]![1]!.body).toBeUndefined();
  });
});

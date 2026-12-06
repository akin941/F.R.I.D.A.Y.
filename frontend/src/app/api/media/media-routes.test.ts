import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 19 D7 BFF routes: the image list/options (auth before the backend,
// the workspace a required UUID), the keep/trash/restore mutations (Origin
// before cookies, ids validated before interpolation) and the image
// passthrough (PNG/JPEG/WebP matching the declared type, or nothing).

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

const ID = "11111111-1111-1111-1111-111111111111";
const WS = "22222222-2222-2222-2222-222222222222";
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3]);
const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0, 0x10, 0xff, 0xd9]);
const WEBP = new Uint8Array([
  ...new TextEncoder().encode("RIFF"),
  4, 0, 0, 0,
  ...new TextEncoder().encode("WEBPVP8 "),
]);
const SVG = new TextEncoder().encode('<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>');
const HTML = new TextEncoder().encode("<html><script>x</script></html>");

const cookieStore = (token?: string) => ({
  get: (name: string) => (name === "friday_access" && token ? { name, value: token } : undefined),
});
const get = (path: string) => new NextRequest(`http://localhost:3001${path}`, { method: "GET" });
const mutate = (path: string, body?: unknown, origin = "http://localhost:3001") =>
  new NextRequest(`http://localhost:3001${path}`, {
    method: "POST",
    headers: { origin, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
function stubBackend(status = 200, body: unknown = {}, headers: Record<string, string> = {}) {
  const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
    async () =>
      new Response(
        body instanceof Uint8Array ? (body as Uint8Array<ArrayBuffer>) : JSON.stringify(body),
        { status, headers },
      ),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const p = <T extends Record<string, string>>(value: T) => ({ params: Promise.resolve(value) });
type Handler = (r: NextRequest, c: unknown) => Promise<Response>;

beforeEach(() => vi.resetAllMocks());

describe("media list/options BFF routes", () => {
  it.each([
    ["@/app/api/media/images/route", "/api/media/images", "/media/images", true],
    ["@/app/api/media/options/route", "/api/media/options", "/media/options", false],
  ] as const)("%s: auth, workspace required and a UUID, then forwarded", async (mod, path, backend, trashed) => {
    const { GET } = (await import(mod)) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore());
    let fetchMock = stubBackend();
    expect((await GET(get(`${path}?workspace=${WS}`), p({}))).status).toBe(401);
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get(path), p({}))).status).toBe(400);
    expect((await GET(get(`${path}?workspace=../x`), p({}))).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    fetchMock = stubBackend(200, { images: [] });
    const response = await GET(get(`${path}?workspace=${WS}&trashed=1&x=2`), p({}));
    expect(response.status).toBe(200);
    const expected = trashed ? `${backend}?workspace=${WS}&trashed=1` : `${backend}?workspace=${WS}`;
    expect(fetchMock.mock.calls[0]![0].endsWith(expected)).toBe(true);
  });

  it("forwards a backend refusal as-is", async () => {
    const { GET } = (await import("@/app/api/media/images/route")) as { GET: Handler };
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(403, { detail: "no", reason: "personal_only" });
    const response = await GET(get(`/api/media/images?workspace=${WS}`), p({}));
    expect(response.status).toBe(403);
    expect(await response.json()).toEqual({ detail: "no", reason: "personal_only" });
  });
});

describe("media image mutations", () => {
  const load = async () =>
    ((await import("@/app/api/media/images/[imageId]/[action]/route")) as { POST: Handler }).POST;

  it.each([
    ["keep", { kept: true }],
    ["trash", undefined],
    ["restore", undefined],
  ] as const)("%s: origin, ids, auth, then forwarded", async (action, body) => {
    const POST = await load();
    const path = `/api/media/images/${ID}/${action}`;
    cookiesMock.mockResolvedValue(cookieStore("token"));
    let fetchMock = stubBackend();
    expect((await POST(mutate(path, body, "https://evil.example"), p({ imageId: ID, action }))).status).toBe(403);
    expect((await POST(mutate(path, body), p({ imageId: "../x", action }))).status).toBe(404);
    expect((await POST(mutate(path, body), p({ imageId: ID, action: "purge" }))).status).toBe(404);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await POST(mutate(path, body), p({ imageId: ID, action }))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    fetchMock = stubBackend(200, { id: ID });
    expect((await POST(mutate(path, body), p({ imageId: ID, action }))).status).toBe(200);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url.endsWith(`/media/images/${ID}/${action}`)).toBe(true);
    expect(init?.method).toBe("POST");
    expect(init?.body === undefined ? undefined : JSON.parse(init.body as string)).toEqual(body);
  });
});

describe("media image passthrough", () => {
  const load = async () =>
    ((await import("@/app/api/media/images/[imageId]/route")) as { GET: Handler }).GET;
  const fetchImage = async () => (await load())(get(`/api/media/images/${ID}`), p({ imageId: ID }));

  it("validates the id and needs a session before the backend", async () => {
    const GET = await load();
    const fetchMock = stubBackend();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/media/images/x"), p({ imageId: "../auth" }))).status).toBe(404);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await GET(get(`/api/media/images/${ID}`), p({ imageId: ID }))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["image/png", PNG],
    ["image/jpeg", JPEG],
    ["image/webp", WEBP],
  ] as const)("passes %s through, uncached, unsniffable and sandboxed", async (type, bytes) => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = stubBackend(200, bytes, { "content-type": type });
    const response = await fetchImage();
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toBe(type);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("content-security-policy")).toBe("default-src 'none'; sandbox");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(bytes);
    expect(fetchMock.mock.calls[0]![0].endsWith(`/media/images/${ID}`)).toBe(true);
  });

  it.each([
    ["a PNG declared as JPEG", PNG, "image/jpeg"],
    ["a WebP declared as PNG", WEBP, "image/png"],
    ["HTML declared as PNG", HTML, "image/png"],
    ["an SVG declared as SVG", SVG, "image/svg+xml"],
    ["an SVG declared as PNG", SVG, "image/png"],
    ["a GIF", new TextEncoder().encode("GIF89a...."), "image/gif"],
    ["JSON", new TextEncoder().encode("{}"), "application/json"],
  ] as const)("refuses %s with 502", async (_label, bytes, type) => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(200, bytes, { "content-type": type });
    const response = await fetchImage();
    expect(response.status).toBe(502);
    expect(response.headers.get("content-type")).toContain("application/json");
  });

  it("refuses an image over 8 MB with 502", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const big = new Uint8Array(8_388_609);
    big.set(PNG);
    stubBackend(200, big, { "content-type": "image/png" });
    expect((await fetchImage()).status).toBe(502);
  });

  it("forwards a backend error status as JSON", async () => {
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(404, { detail: "Not found." }, { "content-type": "application/json" });
    expect((await fetchImage()).status).toBe(404);
  });
});

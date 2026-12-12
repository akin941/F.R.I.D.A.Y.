import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// Phase 7b D10: the reference picture passthrough for the image card --
// the id validated and a session required before the backend; PNG/JPEG
// only, matching the declared type, within 5 MiB; GET only.

const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({ cookies: () => cookiesMock() }));

const ID = "11111111-1111-1111-1111-111111111111";
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3]);
const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0, 0x10, 0xff, 0xd9]);
const WEBP = new Uint8Array([
  ...new TextEncoder().encode("RIFF"),
  4, 0, 0, 0,
  ...new TextEncoder().encode("WEBPVP8 "),
]);
const SVG = new TextEncoder().encode('<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>');

const cookieStore = (token?: string) => ({
  get: (name: string) => (name === "friday_access" && token ? { name, value: token } : undefined),
});
const get = (path: string) => new NextRequest(`http://localhost:3001${path}`, { method: "GET" });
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
const p = (referenceId: string) => ({ params: Promise.resolve({ referenceId }) });

const load = async () =>
  (await import("@/app/api/media/references/[referenceId]/route")) as Record<string, unknown> & {
    GET: (r: NextRequest, c: unknown) => Promise<Response>;
  };

beforeEach(() => vi.resetAllMocks());

describe("media reference passthrough", () => {
  it("is GET only", async () => {
    const mod = await load();
    expect(Object.keys(mod).filter((k) => /^(POST|PUT|PATCH|DELETE)$/.test(k))).toEqual([]);
  });

  it("validates the id and needs a session before the backend", async () => {
    const { GET } = await load();
    const fetchMock = stubBackend();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    expect((await GET(get("/api/media/references/x"), p("../auth"))).status).toBe(404);
    cookiesMock.mockResolvedValue(cookieStore());
    expect((await GET(get(`/api/media/references/${ID}`), p(ID))).status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["image/png", PNG],
    ["image/jpeg", JPEG],
  ] as const)("passes %s through, uncached, unsniffable and sandboxed", async (type, bytes) => {
    const { GET } = await load();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const fetchMock = stubBackend(200, bytes, { "content-type": type });
    const response = await GET(get(`/api/media/references/${ID}`), p(ID));
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toBe(type);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("content-security-policy")).toBe("default-src 'none'; sandbox");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(bytes);
    expect(fetchMock.mock.calls[0]![0].endsWith(`/media/references/${ID}`)).toBe(true);
  });

  it.each([
    ["a WebP (never a reference type)", WEBP, "image/webp"],
    ["a PNG declared as JPEG", PNG, "image/jpeg"],
    ["an SVG declared as PNG", SVG, "image/png"],
    ["JSON", new TextEncoder().encode("{}"), "application/json"],
  ] as const)("refuses %s with 502", async (_label, bytes, type) => {
    const { GET } = await load();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(200, bytes, { "content-type": type });
    const response = await GET(get(`/api/media/references/${ID}`), p(ID));
    expect(response.status).toBe(502);
  });

  it("refuses a picture over 5 MiB with 502", async () => {
    const { GET } = await load();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    const big = new Uint8Array(5_242_881);
    big.set(PNG);
    stubBackend(200, big, { "content-type": "image/png" });
    expect((await GET(get(`/api/media/references/${ID}`), p(ID))).status).toBe(502);
  });

  it("forwards a backend error status", async () => {
    const { GET } = await load();
    cookiesMock.mockResolvedValue(cookieStore("token"));
    stubBackend(403, { detail: "no", reason: "personal_only" }, { "content-type": "application/json" });
    const response = await GET(get(`/api/media/references/${ID}`), p(ID));
    expect(response.status).toBe(403);
    expect(await response.json()).toEqual({ detail: "no", reason: "personal_only" });
  });
});

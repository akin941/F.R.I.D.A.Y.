import { afterEach, describe, expect, it, vi } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { makeTestQueryClient } from "@/test/render";
import { isPermanentApiError } from "@/lib/workshop/api";
import { ApiError } from "@/lib/api-client";
import { useWorkshopEnabled } from "@/lib/workshop/probe";

// Phase 7 closeout: the nav probe retries a transient failure and keeps a
// definite answer (404: the pack is off) for the session.

const ok = () =>
  new Response(JSON.stringify({ enabled: true }), { status: 200, headers: { "content-type": "application/json" } });
const notFound = () =>
  new Response(JSON.stringify({ detail: "Not found." }), { status: 404, headers: { "content-type": "application/json" } });

function renderProbe() {
  const client = makeTestQueryClient();
  return renderHook(() => useWorkshopEnabled(), {
    wrapper: ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

afterEach(() => vi.unstubAllGlobals());

describe("useWorkshopEnabled", () => {
  it("retries a transient failure once and then shows the nav", async () => {
    const fetchMock = vi.fn().mockRejectedValueOnce(new TypeError("network down")).mockResolvedValue(ok());
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderProbe();
    await waitFor(() => expect(result.current).toBe(true), { timeout: 4000 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("never retries a 404: the pack is off", async () => {
    const fetchMock = vi.fn().mockResolvedValue(notFound());
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderProbe();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 1500));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.current).toBe(false);
  });

  it("classifies errors", () => {
    expect(isPermanentApiError(new ApiError(404, { detail: "x" }))).toBe(true);
    expect(isPermanentApiError(new ApiError(403, { detail: "x" }))).toBe(true);
    expect(isPermanentApiError(new ApiError(429, { detail: "x" }))).toBe(false);
    expect(isPermanentApiError(new ApiError(408, { detail: "x" }))).toBe(false);
    expect(isPermanentApiError(new ApiError(502, { detail: "x" }))).toBe(false);
    expect(isPermanentApiError(new TypeError("network"))).toBe(false);
  });
});

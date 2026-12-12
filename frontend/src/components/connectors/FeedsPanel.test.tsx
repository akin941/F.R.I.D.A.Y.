import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { FeedsPanel } from "@/components/connectors/FeedsPanel";

const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
type Handler = () => Response;

function stub(routes: Record<string, Handler | Handler[]>) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const raw = init?.body;
      calls.push({ url, method: init?.method ?? "GET", body: typeof raw === "string" ? JSON.parse(raw) : null });
      const entry = routes[`${init?.method ?? "GET"} ${url}`];
      if (!entry) throw new Error(`unexpected ${url}`);
      const handler = Array.isArray(entry) ? (entry.length > 1 ? entry.shift()! : entry[0]!) : entry;
      return handler();
    }),
  );
  return calls;
}

const ROW = { id: "f1", workspace: "w1", name: "haberler", url: "https://ornek.example/feed.xml", created_at: "2026-12-04T10:00:00Z", deleted_at: null };

afterEach(() => vi.unstubAllGlobals());

describe("FeedsPanel", () => {
  it("adds an https feed and trashes one after confirmation", async () => {
    const calls = stub({
      "GET /api/connectors/feeds?workspace=w1": [json({ results: [] }), json({ results: [ROW] }), json({ results: [] })],
      "POST /api/connectors/feeds?workspace=w1": json(ROW, 201),
      "DELETE /api/connectors/feeds/f1": () => new Response(null, { status: 204 }),
    });
    render(<FeedsPanel workspaceId="w1" />);
    await screen.findByText("Henüz besleme yok.");
    await userEvent.type(screen.getByLabelText("Ad"), "haberler");
    await userEvent.type(screen.getByLabelText("Adres"), "http://insecure.example/feed");
    expect(screen.getByRole("button", { name: "Ekle" })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Adres"));
    await userEvent.type(screen.getByLabelText("Adres"), ROW.url);
    await userEvent.click(screen.getByRole("button", { name: "Ekle" }));
    const row = await screen.findByTestId("feed-f1");
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({ name: "haberler", url: ROW.url });
    await userEvent.click(within(row).getByRole("button", { name: "Sil" }));
    await userEvent.click(await screen.findByRole("button", { name: "Çöp kutusuna taşı" }));
    await waitFor(() => expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1));
  });
});

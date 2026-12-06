import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BrowserHostsPanel } from "@/components/connectors/BrowserHostsPanel";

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

const ROW = {
  id: "h1",
  workspace: "w1",
  host: "ornek.example.org",
  include_subdomains: true,
  created_at: "2026-12-05T10:00:00Z",
  deleted_at: null,
};

afterEach(() => vi.unstubAllGlobals());

describe("BrowserHostsPanel", () => {
  it("adds a host with subdomains and trashes one after confirmation", async () => {
    const calls = stub({
      "GET /api/connectors/browser/hosts?workspace=w1": [json({ results: [] }), json({ results: [ROW] }), json({ results: [] })],
      "POST /api/connectors/browser/hosts?workspace=w1": json(ROW, 201),
      "DELETE /api/connectors/browser/hosts/h1": () => new Response(null, { status: 204 }),
    });
    render(<BrowserHostsPanel workspaceId="w1" />);
    await screen.findByText(/Henüz site yok/);
    const input = screen.getByLabelText("Alan adı");
    for (const bad of ["https://ornek.com", "10.0.0.1", "localhost", "ornek.com/yol", "ornek.com:8080"]) {
      await userEvent.clear(input);
      await userEvent.type(input, bad);
      expect(screen.getByRole("button", { name: "Ekle" })).toBeDisabled();
    }
    await userEvent.clear(input);
    await userEvent.type(input, "Ornek.Example.org.");
    await userEvent.click(screen.getByLabelText("Alt alan adları da"));
    await userEvent.click(screen.getByRole("button", { name: "Ekle" }));
    const row = await screen.findByTestId("browser-host-h1");
    expect(within(row).getByText("alt alan adları dahil")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({
      host: "ornek.example.org",
      include_subdomains: true,
    });
    await userEvent.click(within(row).getByRole("button", { name: "Sil" }));
    await userEvent.click(await screen.findByRole("button", { name: "Çöp kutusuna taşı" }));
    await waitFor(() => expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1));
  });

  it("shows the backend's refusal", async () => {
    stub({
      "GET /api/connectors/browser/hosts?workspace=w1": json({ results: [] }),
      "POST /api/connectors/browser/hosts?workspace=w1": json({ detail: "The host is not allowed (ip_literal)." }, 400),
    });
    render(<BrowserHostsPanel workspaceId="w1" />);
    await screen.findByText(/Henüz site yok/);
    await userEvent.type(screen.getByLabelText("Alan adı"), "ornek.com");
    await userEvent.click(screen.getByRole("button", { name: "Ekle" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});

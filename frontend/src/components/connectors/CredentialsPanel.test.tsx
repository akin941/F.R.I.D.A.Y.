import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CredentialsPanel } from "@/components/connectors/CredentialsPanel";

type Handler = () => Response;
const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });

function stub(routes: Record<string, Handler | Handler[]>) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const raw = init?.body;
      calls.push({ url, method: init?.method ?? "GET", body: typeof raw === "string" ? JSON.parse(raw) : null });
      const entry = routes[`${init?.method ?? "GET"} ${url}`];
      if (!entry) throw new Error(`unexpected ${init?.method ?? "GET"} ${url}`);
      const handler = Array.isArray(entry) ? (entry.length > 1 ? entry.shift()! : entry[0]!) : entry;
      return handler();
    }),
  );
  return calls;
}

const ROW = {
  id: "c1",
  workspace: "w1",
  connector: "github",
  name: "token",
  kind: "bearer",
  hint: "abcd",
  created_at: "2026-12-01T07:00:00Z",
  rotated_at: null,
  last_used_at: null,
  deleted_at: null,
};
const LIST = { connectors: ["github", "google"], kinds: ["api_key", "bearer", "basic"], key_configured: true };

afterEach(() => vi.unstubAllGlobals());

describe("CredentialsPanel", () => {
  it("stores a value once and clears it from the form", async () => {
    const calls = stub({
      "GET /api/connectors/credentials?workspace=w1": [json({ ...LIST, results: [] }), json({ ...LIST, results: [ROW] })],
      "POST /api/connectors/credentials?workspace=w1": json(ROW, 201),
    });
    render(<CredentialsPanel workspaceId="w1" />);
    await screen.findByText("Henüz kimlik bilgisi yok.");
    await userEvent.type(screen.getByLabelText("Ad"), "token");
    const value = screen.getByLabelText("Değer");
    expect(value).toHaveAttribute("type", "password");
    await userEvent.type(value, "secret-value-123");
    await userEvent.click(screen.getByRole("button", { name: "Kaydet" }));
    await screen.findByText(/bir daha gösterilmeyecek/);
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({
      connector: "github",
      name: "token",
      kind: "bearer",
      value: "secret-value-123",
    });
    expect(screen.getByLabelText("Değer")).toHaveValue("");
    const row = await screen.findByTestId("credential-c1");
    expect(within(row).getByText("…abcd")).toBeInTheDocument();
    expect(screen.queryByText("secret-value-123")).not.toBeInTheDocument();
  });

  it("rotates and trashes after confirmation; warns without a key", async () => {
    const calls = stub({
      "GET /api/connectors/credentials?workspace=w1": json({ ...LIST, key_configured: false, results: [ROW] }),
      "POST /api/connectors/credentials/c1/rotate": json({ ...ROW, hint: "" }),
      "DELETE /api/connectors/credentials/c1": () => new Response(null, { status: 204 }),
    });
    render(<CredentialsPanel workspaceId="w1" />);
    expect(await screen.findByTestId("credentials-no-key")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Kaydet" })).toBeDisabled();
    const row = screen.getByTestId("credential-c1");
    await userEvent.click(within(row).getByRole("button", { name: "Yenile" }));
    await userEvent.type(within(row).getByLabelText("Yeni değer"), "new");
    await userEvent.click(within(row).getByRole("button", { name: "Değeri değiştir" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/rotate"))).toBe(true));
    expect(calls.find((c) => c.url.endsWith("/rotate"))!.body).toEqual({ value: "new" });
    await userEvent.click(within(screen.getByTestId("credential-c1")).getByRole("button", { name: "Sil" }));
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(await screen.findByRole("button", { name: "Çöp kutusuna taşı" }));
    await waitFor(() => expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1));
  });
});

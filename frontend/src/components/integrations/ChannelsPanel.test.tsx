import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ChannelsPanel } from "@/components/integrations/ChannelsPanel";

type Handler = () => Response;
const json = (body: unknown, status = 200) => () =>
  new Response(status === 204 ? null : JSON.stringify(body), { status });

function stub(routes: Record<string, Handler>) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const raw = init?.body;
      calls.push({ url, method, body: typeof raw === "string" ? JSON.parse(raw) : null });
      const handler = routes[`${method} ${url}`];
      if (!handler) throw new Error(`unexpected ${method} ${url}`);
      return handler();
    }),
  );
  return calls;
}

const ACCOUNT = {
  id: "a1",
  workspace: "w1",
  kind: "telegram",
  enabled: true,
  personal: false,
  pairing_mode: "reply",
  last_ok_at: null,
  last_error: "",
  pairing_locked_until: null,
  created_at: "2026-12-01T07:00:00Z",
};
const REQUEST = {
  id: "r1",
  account: "a1",
  kind: "telegram",
  pairing_mode: "reply",
  display: "Ali",
  code: null,
  created_at: "2026-12-04T07:00:00Z",
  expires_at: "2026-12-04T08:00:00Z",
};
const PEER = {
  id: "p1",
  account: "a1",
  kind: "telegram",
  display: "Ayşe",
  conversation: "c1",
  paired_at: "2026-12-01T07:00:00Z",
  revoked_at: null,
};

function baseRoutes(overrides: Record<string, Handler> = {}) {
  return {
    "GET /api/channels/accounts?workspace=w1": json({ results: [ACCOUNT] }),
    "GET /api/channels/pairing?workspace=w1": json({ results: [REQUEST] }),
    "GET /api/channels/peers?workspace=w1": json({ results: [PEER] }),
    ...overrides,
  };
}

afterEach(() => vi.unstubAllGlobals());

describe("ChannelsPanel", () => {
  it("lists accounts, pending requests and peers", async () => {
    stub(baseRoutes());
    render(<ChannelsPanel workspaceId="w1" />);
    const account = await screen.findByTestId("channel-account");
    expect(within(account).getByLabelText("Açık")).toBeChecked();
    expect(within(account).getByText(/boş bağlamla/)).toBeInTheDocument();
    expect(screen.getByTestId("pairing-request")).toHaveTextContent("Ali");
    expect(screen.getByTestId("channel-peer")).toHaveTextContent("Ayşe");
    // Telegram exists already: the add picker offers the other kinds.
    expect(screen.getByLabelText("Kanal")).toHaveDisplayValue("Discord");
  });

  it("approves a request with the typed code", async () => {
    const calls = stub(
      baseRoutes({ "POST /api/channels/pairing/r1/approve": json(PEER, 201) }),
    );
    render(<ChannelsPanel workspaceId="w1" />);
    await screen.findByTestId("pairing-request");
    const approve = screen.getByRole("button", { name: "Onayla" });
    expect(approve).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Eşleşme kodu"), "ABCD-EFGH");
    await userEvent.click(approve);
    await screen.findByText("Gönderen eşleşti.");
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({ code: "ABCD-EFGH" });
  });

  it("shows the Turkish message for a wrong code", async () => {
    stub(
      baseRoutes({
        "POST /api/channels/pairing/r1/approve": json(
          { detail: "The code does not match.", code: "channel.pairing_code_mismatch" },
          400,
        ),
      }),
    );
    render(<ChannelsPanel workspaceId="w1" />);
    await screen.findByTestId("pairing-request");
    await userEvent.type(screen.getByLabelText("Eşleşme kodu"), "AAAA-AAAA");
    await userEvent.click(screen.getByRole("button", { name: "Onayla" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Eşleşme kodu tutmadı.");
  });

  it("flips the personal flag and adds an account", async () => {
    const calls = stub(
      baseRoutes({
        "PATCH /api/channels/accounts/a1": json({ ...ACCOUNT, personal: true }),
        "POST /api/channels/accounts?workspace=w1": json({ ...ACCOUNT, id: "a2", kind: "discord" }, 201),
      }),
    );
    render(<ChannelsPanel workspaceId="w1" />);
    const account = await screen.findByTestId("channel-account");
    await userEvent.click(within(account).getByLabelText(/Kişisel/));
    await userEvent.click(screen.getByRole("button", { name: "Hesap ekle" }));
    await screen.findByText(/Hesap eklendi/);
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ personal: true });
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({ kind: "discord" });
  });
});

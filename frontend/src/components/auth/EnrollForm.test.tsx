import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { EnrollForm, guessDeviceName } from "@/components/auth/EnrollForm";
import { tr } from "@/lib/i18n/tr";

const replace = vi.fn();
const push = vi.fn();
const refresh = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, push, refresh }),
}));

function jsonResponse(status: number, body: unknown = {}) {
  return new Response(JSON.stringify(body), { status });
}

describe("EnrollForm", () => {
  beforeEach(() => {
    replace.mockReset();
    push.mockReset();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("resumes straight into the app when this browser is already a trusted device", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    render(<EnrollForm />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/chat"));
    expect(fetchMock).toHaveBeenCalledWith("/api/auth/session/start", expect.anything());
    expect(screen.queryByLabelText("Eşleştirme kodu")).not.toBeInTheDocument();
  });

  it("enrolls with a code and a device name", async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
      async (url) =>
        url === "/api/auth/session/start" ? jsonResponse(401) : jsonResponse(201, { user: {} }),
    );
    vi.stubGlobal("fetch", fetchMock);
    render(<EnrollForm />);

    const code = await screen.findByLabelText("Eşleştirme kodu");
    await userEvent.type(code, " 1234 5678 ");
    const name = screen.getByLabelText("Cihaz adı");
    await userEvent.clear(name);
    await userEvent.type(name, "Ofis Mac");
    await userEvent.click(screen.getByRole("button", { name: "Cihazı eşleştir" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/chat"));
    const [, init] = fetchMock.mock.calls.find(([url]) => url === "/api/auth/enroll")!;
    expect(JSON.parse(init!.body as string)).toEqual({
      code: "1234 5678",
      device_name: "Ofis Mac",
    });
  });

  it.each([
    [400, "invalid_code", "yanlış, süresi dolmuş ya da daha önce kullanılmış"],
    [400, "invalid_code", "make friday-pair"],
    [403, "pin_network_refused", "yalnızca yerel ağdan"],
    [429, undefined, "bir saati bulabilir"],
    [500, undefined, "make friday yaz"],
    [403, undefined, "http://localhost:3001 adresini aç"],
    [403, "permission_denied", "Cihaz eşleştirilemedi"],
    [400, undefined, "Cihaz eşleştirilemedi"],
  ])("explains a %s (%s) refusal", async (status, code, message) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/auth/session/start" ? jsonResponse(401) : jsonResponse(status, { code }),
      ),
    );
    render(<EnrollForm />);
    await userEvent.type(await screen.findByLabelText("Eşleştirme kodu"), "00000000");
    await userEvent.click(screen.getByRole("button", { name: "Cihazı eşleştir" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(push).not.toHaveBeenCalled();
  });

  it.each([
    [403, tr.enroll.wrongAddress],
    [401, tr.enroll.notTrusted],
  ])("explains a %s when resuming after a sign-out", async (status, message) => {
    window.history.pushState({}, "", "/enroll?signed_out=1");
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(status, { detail: "x" })));
    render(<EnrollForm />);
    await userEvent.click(await screen.findByRole("button", { name: "Bu cihazla devam et" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    window.history.pushState({}, "", "/enroll");
  });

  it("says how to start Friday when nothing answers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "/api/auth/session/start") return jsonResponse(401);
        throw new TypeError("Failed to fetch");
      }),
    );
    render(<EnrollForm />);
    await userEvent.type(await screen.findByLabelText("Eşleştirme kodu"), "00000000");
    await userEvent.click(screen.getByRole("button", { name: "Cihazı eşleştir" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("make friday yaz");
  });

  it("says first how to get a code on this Mac, with a command to copy", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(401)));
    const user = userEvent.setup();
    const copied = vi.spyOn(navigator.clipboard, "writeText");
    render(<EnrollForm />);
    const input = await screen.findByLabelText("Eşleştirme kodu");
    const here = screen.getByText(tr.enroll.onThisMac);
    const other = screen.getByText(tr.enroll.otherDevice);
    expect(here.compareDocumentPosition(input)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(input.compareDocumentPosition(other)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    await user.click(screen.getByRole("button", { name: "Komutu kopyala" }));
    expect(copied).toHaveBeenCalledWith("make friday-pair");
    expect(await screen.findByText("Kopyalandı")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("manage.py");
  });

  it("names a command and a button that exist", () => {
    const root = path.resolve(__dirname, "../../../..");
    const makefile = readFileSync(path.join(root, "Makefile"), "utf8");
    expect(makefile).toContain(`\n${tr.enroll.command.replace("make ", "")}:`);
    expect(existsSync(path.join(root, "deploy/host/friday_pair.py"))).toBe(true);
    const devices = readFileSync(
      path.join(root, "frontend/src/components/integrations/DevicesPanel.tsx"),
      "utf8",
    );
    expect(devices).toContain("Yeni cihaz eşleştir");
    expect(tr.enroll.otherDeviceHint).toContain("“Yeni cihaz eşleştir”");
  });

  it("has no password field", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(401)));
    const { container } = render(<EnrollForm />);
    await screen.findByLabelText("Eşleştirme kodu");
    expect(container.querySelector('input[type="password"]')).toBeNull();
  });

  it("does not resume on its own after an explicit sign-out", async () => {
    window.history.pushState({}, "", "/enroll?signed_out=1");
    const fetchMock = vi.fn(async () => jsonResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    render(<EnrollForm />);
    const resume = await screen.findByRole("button", { name: "Bu cihazla devam et" });
    expect(fetchMock).not.toHaveBeenCalled();
    await userEvent.click(resume);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/chat"));
    window.history.pushState({}, "", "/enroll");
  });
});

describe("guessDeviceName", () => {
  it.each([
    ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/140 Safari/537", "Mac — Chrome"],
    ["Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Version/18 Mobile Safari/604", "iPhone — Safari"],
    ["Mozilla/5.0 (Windows NT 10.0) Firefox/140", "Windows — Firefox"],
  ])("%s -> %s", (ua, expected) => {
    expect(guessDeviceName(ua)).toBe(expected);
  });
});

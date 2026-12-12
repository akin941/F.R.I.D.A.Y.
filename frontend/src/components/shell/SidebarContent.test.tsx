import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Sidebar } from "@/components/shell/Sidebar";
import { SidebarContent } from "@/components/shell/SidebarContent";
import { renderWithClient } from "@/test/render";

const { nav } = vi.hoisted(() => ({ nav: { pathname: "/agents/a1" } }));

vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }),
}));

const WORKSPACES = [
  { id: "w1", name: "Kişisel", type: "personal" as const, role: "owner" },
  { id: "w2", name: "Acme", type: "company" as const, role: "owner" },
];

vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({
    user: { id: "u1", email: "owner@test.dev", name: "Owner", is_agent: false },
    loading: false,
    workspaces: WORKSPACES,
    activeWorkspace: WORKSPACES[0],
    setActiveWorkspaceId: vi.fn(),
  }),
}));

function summary(w1Pending: number, w2Pending: number, w1Harness = 0) {
  return {
    workspaces: [
      { workspace: "w1", pending_approvals: w1Pending, live_harness_jobs: w1Harness, live_agents: 0 },
      { workspace: "w2", pending_approvals: w2Pending, live_harness_jobs: 0, live_agents: 0 },
    ],
    totals: {
      pending_approvals: w1Pending + w2Pending,
      live_harness_jobs: w1Harness,
      live_agents: 0,
    },
  };
}

function stubSummary(body: unknown, workshopStatus = 404) {
  const fetchMock = vi.fn(async (input: string) => {
    if (input === "/api/activity/summary") return new Response(JSON.stringify(body));
    // Phase 7 D12: the Workshop pack's status probe (404 = the pack is off).
    if (input === "/api/workshop/status") {
      return new Response(JSON.stringify(workshopStatus === 200 ? { enabled: true } : { detail: "Not found." }), {
        status: workshopStatus,
      });
    }
    throw new Error(`unexpected fetch ${input}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("SidebarContent", () => {
  beforeEach(() => {
    nav.pathname = "/agents/a1";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders the grouped navigation, with the voice entry back (Phase 6)", () => {
    stubSummary(summary(0, 0));
    renderWithClient(<SidebarContent />);

    const navigation = screen.getByRole("navigation", { name: "Ana menü" });
    const work = within(navigation).getByRole("list", { name: "Çalışma" });
    expect(within(work).getAllByRole("link").map((l) => l.textContent)).toEqual([
      "Sohbet",
      "Sesli",
      "HUD",
      "Onaylar",
      "Harness",
      "Oturumlar",
    ]);
    // Phase 6 A8: the HUD route, next to voice.
    expect(within(navigation).getByRole("link", { name: "HUD" })).toHaveAttribute("href", "/hud");
    for (const group of ["Hafıza", "Firma", "Otomasyon", "Ayarlar"]) {
      expect(within(navigation).getByRole("list", { name: group })).toBeInTheDocument();
    }
    expect(within(navigation).getByRole("link", { name: "Sesli" })).toHaveAttribute("href", "/voice");
  });

  it("hides the Workshop item while the pack's status probe answers 404 (Phase 7 D12)", async () => {
    const fetchMock = stubSummary(summary(0, 0));
    renderWithClient(<SidebarContent />);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/workshop/status", expect.anything()));
    expect(screen.queryByRole("link", { name: "Atölye" })).not.toBeInTheDocument();
  });

  it("shows the Workshop item when the pack answers 200", async () => {
    stubSummary(summary(0, 0), 200);
    renderWithClient(<SidebarContent />);
    const work = screen.getByRole("list", { name: "Çalışma" });
    expect(await within(work).findByRole("link", { name: "Atölye" })).toHaveAttribute("href", "/workshop");
  });

  it("offers the voice mute toggle in the shell (A6)", async () => {
    stubSummary(summary(0, 0));
    renderWithClient(<SidebarContent />);
    const toggle = screen.getByRole("button", { name: "Sesi kapat" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(toggle);
    expect(window.localStorage.getItem("friday:voice:muted")).toBe("1");
    expect(screen.getByRole("button", { name: "Sesi aç" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "Sesi aç" }));
    expect(window.localStorage.getItem("friday:voice:muted")).toBeNull();
  });

  it("marks the current section with aria-current, detail routes included", () => {
    stubSummary(summary(0, 0));
    renderWithClient(<SidebarContent />);

    expect(screen.getByRole("link", { name: "Ajanlar" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Sohbet" })).not.toHaveAttribute("aria-current");
  });

  it("shows the active workspace's pending approvals and flags other workspaces", async () => {
    stubSummary(summary(3, 2, 1));
    renderWithClient(<SidebarContent />);

    expect(
      await screen.findByRole("link", {
        name: "Onaylar, 3 bekleyen onay, Diğer çalışma alanlarında 2 bekleyen onay",
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Harness, 1 çalışan iş" })).toBeInTheDocument();
  });

  it("shows no approvals badge when nothing is pending anywhere", async () => {
    const fetchMock = stubSummary(summary(0, 0));
    renderWithClient(<SidebarContent />);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.getByRole("link", { name: "Onaylar" })).toBeInTheDocument();
  });

  it("has a theme switch", () => {
    stubSummary(summary(0, 0));
    renderWithClient(<SidebarContent />);
    expect(screen.getByRole("radiogroup", { name: "Tema" })).toBeInTheDocument();
  });
});

describe("Sidebar (mobile)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("opens the navigation in a sheet and closes it on navigation", async () => {
    stubSummary(summary(0, 0));
    const user = userEvent.setup();
    renderWithClient(<Sidebar />);

    await user.click(screen.getByRole("button", { name: "Menüyü aç" }));
    const sheet = await screen.findByRole("dialog", { name: "Menü" });
    const link = within(sheet).getByRole("link", { name: "Görevler" });
    link.addEventListener("click", (event) => event.preventDefault());
    await user.click(link);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

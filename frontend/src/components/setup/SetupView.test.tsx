import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SetupView } from "@/components/setup/SetupView";
import { tr } from "@/lib/i18n/tr";
import { POLL_SLOW_MS } from "@/lib/query/polling";
import { renderWithClient } from "@/test/render";
import type { ApiSetup, ApiSetupItem, SetupReason, SetupState } from "@/types/api";

function item(reason: SetupReason, state: SetupState, last_seen_at: string | null = null) {
  return { id: reason.split(".")[0], state, reason, last_seen_at } as ApiSetupItem;
}

const LATER = [item("google.later", "later"), item("briefing.later", "later")];
const FRESH: ApiSetup = {
  items: [
    item("brain.missing", "missing"),
    item("start.ready", "ready"),
    item("voice.missing", "missing"),
    item("mac.not_paired", "missing"),
    ...LATER,
  ],
  next: "brain",
};
const DONE: ApiSetup = {
  items: [
    item("brain.ready", "ready"),
    item("start.ready", "ready"),
    item("voice.ready", "ready"),
    item("mac.ready", "ready"),
    ...LATER,
  ],
  next: null,
};

function answer(...answers: [body: unknown, status?: number][]) {
  const fetchMock = vi.fn(async (input: string) => {
    expect(input).toMatch(/^\/api\/setup(\?fresh=1)?$/);
    const [body, status = 200] = answers.length > 1 ? answers.shift()! : answers[0]!;
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SetupView", () => {
  it("lists six items in order, each with its state in words", async () => {
    answer([FRESH]);
    renderWithClient(<SetupView />);
    const rows = await screen.findAllByRole("listitem");
    expect(rows.map((row) => within(row).getByRole("heading", { level: 2 }).textContent)).toEqual([
      "Beyin",
      "Çalışma durumu",
      "Ses",
      "Mac uygulaması",
      "Google",
      "Brifing",
    ]);
    expect(rows.map((row) => row.querySelector("[data-status]")!.textContent)).toEqual([
      "Eksik",
      "Hazır",
      "Eksik",
      "Eksik",
      "Sonraki aşamada gelecek",
      "Sonraki aşamada gelecek",
    ]);
  });

  it("shows the next step of the first missing item only, with its command", async () => {
    answer([FRESH]);
    const user = userEvent.setup();
    const copied = vi.spyOn(navigator.clipboard, "writeText");
    renderWithClient(<SetupView />);
    const step = await screen.findByTestId("setup-next-step");
    expect(screen.getAllByTestId("setup-next-step")).toHaveLength(1);
    expect(screen.getByTestId("setup-brain")).toContainElement(step);
    expect(screen.getByTestId("setup-brain")).toHaveAttribute("aria-current", "step");
    expect(screen.getByText("Sıradaki adım: Beyin")).toBeInTheDocument();
    expect(within(step).getByText("make friday-brain")).toBeInTheDocument();
    await user.click(within(step).getByRole("button", { name: "Komutu kopyala" }));
    expect(copied).toHaveBeenCalledWith("make friday-brain");
    expect(await within(step).findByText("Kopyalandı")).toBeInTheDocument();
  });

  it("says so when the command could not be copied", async () => {
    answer([FRESH]);
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("no"));
    renderWithClient(<SetupView />);
    await user.click(await screen.findByRole("button", { name: "Komutu kopyala" }));
    expect(await screen.findByText(tr.setup.copyFailed)).toBeInTheDocument();
  });

  it("links to the page where the step is done", async () => {
    answer([{ ...DONE, items: [item("mac.not_paired", "missing"), ...LATER], next: "mac" }]);
    renderWithClient(<SetupView />);
    const link = await screen.findByRole("link", { name: "Cihazlar sayfasını aç" });
    expect(link).toHaveAttribute("href", "/devices");
    expect(screen.queryByRole("button", { name: "Komutu kopyala" })).not.toBeInTheDocument();
  });

  it("links to Tanışalım in a line of its own, not as a seventh item", async () => {
    answer([DONE]);
    renderWithClient(<SetupView />);
    const link = await screen.findByRole("link", { name: "Tanışalım" });
    expect(link).toHaveAttribute("href", "/tanisalim");
    expect(link.closest("li")).toBeNull();
    expect(screen.getAllByRole("listitem")).toHaveLength(6);
  });

  it("shows what is switched off without alarm, and quietly how to switch it on", async () => {
    answer([
      {
        items: [item("voice.off", "off"), item("mac.away", "trouble"), ...LATER],
        next: "mac",
      },
    ]);
    renderWithClient(<SetupView />);
    const voice = await screen.findByTestId("setup-voice");
    expect(voice.querySelector("[data-status]")).toHaveTextContent("Kapalı");
    expect(voice).toHaveTextContent("Sesi sen kapattın; Friday yazıyla çalışır.");
    expect(voice).toHaveTextContent("FRIDAY_START_VOICE satırını sil");
    expect(voice).not.toHaveAttribute("aria-current");
    expect(screen.getByTestId("setup-mac")).toHaveTextContent("FRIDAY_START_MAC_APP=false");
  });

  it("keeps the way to leave a part out to the item that is next", async () => {
    answer([FRESH]);
    renderWithClient(<SetupView />);
    expect(await screen.findByTestId("setup-voice")).not.toHaveTextContent("isteğe bağlı");
  });

  it("asks nothing of the owner when only later phases are left", async () => {
    answer([DONE]);
    renderWithClient(<SetupView />);
    expect(await screen.findByText(tr.setup.allReady)).toBeInTheDocument();
    expect(screen.queryByTestId("setup-next-step")).not.toBeInTheDocument();
    expect(screen.getByTestId("setup-google")).toHaveTextContent("yapman gereken bir şey yok");
  });

  it.each([
    [new Date(Date.now() - 3 * 3600_000).toISOString(), "Son görülme: 3 saat önce."],
    [null, "Henüz hiç bağlanmadı."],
  ])("says when an absent Mac was seen (%s)", async (seen, words) => {
    answer([{ items: [item("mac.away", "trouble", seen)], next: "mac" }]);
    renderWithClient(<SetupView />);
    const mac = await screen.findByTestId("setup-mac");
    expect(mac).toHaveTextContent(words);
    expect(mac).toHaveTextContent("buradan görülemez");
    expect(mac).toHaveTextContent("Sorunlu");
  });

  it("survives a reason it has no words for", async () => {
    answer([{ items: [{ ...FRESH.items[0], reason: "brain.new" }], next: "brain" }]);
    renderWithClient(<SetupView />);
    expect(await screen.findByText(tr.setup.unknown)).toBeInTheDocument();
  });

  it("has the live region on the page before it says what is next", async () => {
    answer([FRESH]);
    renderWithClient(<SetupView />);
    const live = screen.getByRole("status");
    expect(live).toHaveTextContent(tr.common.loading);
    await screen.findByTestId("setup-brain");
    expect(live).toBeInTheDocument();
    expect(live).toHaveTextContent("Sıradaki adım: Beyin");
  });

  it("looks again on purpose, and only then asks for a fresh answer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fetchMock = answer([FRESH]);
      renderWithClient(<SetupView />);
      const button = await screen.findByRole("button", { name: tr.setup.refresh });
      await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(button);
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
      await vi.advanceTimersByTimeAsync(POLL_SLOW_MS + 1000);
      expect(fetchMock.mock.calls.map(([url]) => url).slice(0, 3)).toEqual([
        "/api/setup",
        "/api/setup?fresh=1",
        "/api/setup",
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("says that it is loading, and that there is nothing", async () => {
    answer([{ items: [], next: null }]);
    renderWithClient(<SetupView />);
    expect(screen.getByRole("status")).toHaveTextContent(tr.common.loading);
    expect(await screen.findByText(tr.setup.empty)).toBeInTheDocument();
  });

  it("shows a failed load with a retry that works", async () => {
    answer([{}, 500], [FRESH]);
    renderWithClient(<SetupView />);
    expect(await screen.findByRole("alert")).toHaveTextContent(tr.setup.loadFailed);
    await userEvent.click(screen.getByRole("button", { name: tr.common.retry }));
    expect(await screen.findByTestId("setup-brain")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the old answer, marked as old, when a refresh fails", async () => {
    answer([FRESH], [{}, 500]);
    renderWithClient(<SetupView />);
    await userEvent.click(await screen.findByRole("button", { name: tr.setup.refresh }));
    expect(await screen.findByRole("alert")).toHaveTextContent(tr.setup.refreshFailed);
    expect(screen.getByTestId("setup-brain")).toBeInTheDocument();
  });

  it.each([
    [{ code: "owner_required" }, 403, false],
    [FRESH, 200, true],
  ])("asks again by itself only while it is answered (%o, %i)", async (body, status, again) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fetchMock = answer([body, status]);
      renderWithClient(<SetupView />);
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      if (!again) {
        expect(await screen.findByRole("alert")).toHaveTextContent("yalnızca kurulum sahibi");
      }
      const before = fetchMock.mock.calls.length;
      await vi.advanceTimersByTimeAsync(POLL_SLOW_MS + 1000);
      expect(fetchMock.mock.calls.length > before).toBe(again);
    } finally {
      vi.useRealTimers();
    }
  });
});

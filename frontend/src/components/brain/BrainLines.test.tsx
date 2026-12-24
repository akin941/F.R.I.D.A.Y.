import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { ChatBrainLine, HudBrainPanel } from "@/components/brain/BrainLines";
import { tr } from "@/lib/i18n/tr";
import { POLL_MINUTE_MS } from "@/lib/query/polling";
import { renderWithClient } from "@/test/render";
import type { ApiBrainMonth, ApiBrainStatus } from "@/types/api";

const MONTH: ApiBrainMonth = {
  spent_usd: "1.24",
  limit_usd: "10.00",
  percent: 12,
  warning: false,
  exhausted: false,
  resets_on: "2027-01-01",
};

function answer(body: ApiBrainStatus | { code: string }, status = 200) {
  const fetchMock = vi.fn(async (input: string) => {
    expect(input).toBe("/api/hud/brain");
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ChatBrainLine", () => {
  it("shows the month quietly while all is well", async () => {
    answer({ brain: "connected", month: MONTH });
    renderWithClient(<ChatBrainLine />);
    expect(await screen.findByText("Bu ay 1,24 $ / 10 $")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it.each<[string, ApiBrainStatus, RegExp]>([
    [
      "near the limit",
      { brain: "connected", month: { ...MONTH, spent_usd: "8.50", percent: 85, warning: true } },
      /%85 kadarı harcandı.*1 Ocak/,
    ],
    [
      "at the limit",
      {
        brain: "connected",
        month: { ...MONTH, spent_usd: "10.00", percent: 100, warning: true, exhausted: true },
      },
      /harcama sınırına \(10 \$\) gelindi.*1 Ocak.*make friday-brain/,
    ],
    ["without a brain", { brain: "none", month: MONTH }, /Beyin bağlı değil.*make friday-brain/],
    ["without personal data", { brain: "restricted", month: MONTH }, /kişisel veriye izinli değil/],
  ])("says it in words %s", async (_name, status, words) => {
    answer(status);
    renderWithClient(<ChatBrainLine />);
    expect(await screen.findByRole("status")).toHaveTextContent(words);
    expect(screen.getByRole("link", { name: "Kurulum sayfası" })).toHaveAttribute("href", "/kurulum");
  });

  it.each([ChatBrainLine, HudBrainPanel])("says quietly that only this Mac answers", async (Line) => {
    answer({ brain: "local", month: null });
    renderWithClient(<Line />);
    const note = await screen.findByText(/yalnızca bu Mac'teki bir model yanıtlayabilir/);
    expect(note).toHaveTextContent("make friday-brain");
    expect(note).toHaveTextContent("Bulut beyni bağlı değil");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it.each([
    [401, false],
    [403, false],
    [503, true],
  ])("after a %i it asks again later: %s", async (status, again) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fetchMock = answer({ code: "x" }, status);
      renderWithClient(<ChatBrainLine />);
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      await vi.advanceTimersByTimeAsync(1000); // a 401 is retried once on its own
      const before = fetchMock.mock.calls.length;
      await vi.advanceTimersByTimeAsync(POLL_MINUTE_MS + 1000);
      expect(fetchMock.mock.calls.length > before).toBe(again);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows nothing to anyone but the owner", async () => {
    const fetchMock = answer({ code: "channel_forbidden" }, 403);
    const { container } = renderWithClient(<ChatBrainLine />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

describe("HudBrainPanel", () => {
  it("is a labelled panel that says what is counted apart", async () => {
    answer({ brain: "other", month: MONTH });
    renderWithClient(<HudBrainPanel />);
    const panel = await screen.findByRole("region", { name: tr.brain.heading });
    expect(panel).toHaveTextContent("Bu ay 1,24 $ / 10 $");
    expect(panel).toHaveTextContent(tr.brain.harnessApart);
    expect(within(panel).getByRole("link", { name: "Kurulum sayfası" })).toHaveAttribute(
      "href",
      "/kurulum",
    );
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("warns, and says so when there is no limit", async () => {
    answer({ brain: "none", month: null });
    renderWithClient(<HudBrainPanel />);
    expect(await screen.findByRole("status")).toHaveTextContent(tr.brain.notConnected);
    expect(screen.getByTestId("hud-brain")).toHaveTextContent(tr.brain.noLimit);
  });
});

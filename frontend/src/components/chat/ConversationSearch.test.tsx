import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ConversationSearch, snippetParts } from "@/components/chat/ConversationSearch";
import { renderWithClient } from "@/test/render";
import type { ApiSessionSearchResponse } from "@/types/api";

// Phase 17 D6: the /chat search box -- debounced, own-conversation results
// through the BFF, highlights rendered as text (never markup), a result
// opens its conversation.

const START = "";
const STOP = "";
const WS = "22222222-2222-2222-2222-222222222222";

function response(overrides: Partial<ApiSessionSearchResponse> = {}): ApiSessionSearchResponse {
  return {
    workspace: WS,
    highlight: { start: START, stop: STOP },
    results: [
      {
        message_id: "m1",
        conversation_id: "c-tatil",
        conversation_title: "Tatil",
        role: "user",
        input_mode: "voice",
        channel: "web",
        created_at: "2026-11-20T10:00:00Z",
        snippet: `${START}Zeppelin${STOP} müzesi <img src=x onerror=alert(1)>`,
      },
      {
        message_id: "m2",
        conversation_id: "c-eski",
        conversation_title: "",
        role: "assistant",
        input_mode: "text",
        channel: "web",
        created_at: "2026-11-19T10:00:00Z",
        snippet: `cumartesi ${START}zeppelin${STOP} açık`,
      },
    ],
    ...overrides,
  };
}

function mockFetch(handler: (url: string) => Response) {
  const fn = vi.fn(async (input: string) => handler(input));
  vi.stubGlobal("fetch", fn);
  return fn;
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function renderSearch(onSelect = vi.fn(), disabled = false) {
  renderWithClient(<ConversationSearch workspaceId={WS} onSelect={onSelect} disabled={disabled} />);
  return { onSelect, input: screen.getByRole("searchbox", { name: "Sohbetlerde ara" }) };
}

beforeEach(() => {
  vi.resetAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("snippetParts", () => {
  it("splits on the markers and keeps the rest as plain text", () => {
    expect(snippetParts(`a ${START}b${STOP} c`, START, STOP)).toEqual([
      { text: "a ", highlight: false },
      { text: "b", highlight: true },
      { text: " c", highlight: false },
    ]);
  });

  it("tolerates an unclosed highlight and no markers", () => {
    expect(snippetParts(`x ${START}y`, START, STOP)).toEqual([
      { text: "x ", highlight: false },
      { text: "y", highlight: true },
    ]);
    expect(snippetParts("plain", START, STOP)).toEqual([{ text: "plain", highlight: false }]);
    expect(snippetParts("", START, STOP)).toEqual([]);
  });

  it("returns plain text (and terminates) when a marker is empty", () => {
    expect(snippetParts("a b", "", "")).toEqual([{ text: "a b", highlight: false }]);
    expect(snippetParts("a b", START, "")).toEqual([{ text: "a b", highlight: false }]);
    expect(snippetParts("a b", "", STOP)).toEqual([{ text: "a b", highlight: false }]);
    expect(snippetParts("", "", "")).toEqual([]);
  });
});

describe("ConversationSearch", () => {
  it("does not search for fewer than 2 characters", async () => {
    const fetchMock = mockFetch(() => json(response()));
    const { input } = renderSearch();
    await userEvent.type(input, "z");
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("searches the workspace through the BFF and renders highlighted results as text", async () => {
    const fetchMock = mockFetch(() => json(response()));
    const { input } = renderSearch();
    await userEvent.type(input, "zeppelin");

    expect(await screen.findByText("Tatil")).toBeInTheDocument();
    // One request for the settled value (debounced), workspace + query encoded.
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const url = new URL(fetchMock.mock.calls[0]![0], "http://localhost");
    expect(url.pathname).toBe("/api/assistant/search");
    expect(url.searchParams.get("q")).toBe("zeppelin");
    expect(url.searchParams.get("workspace")).toBe(WS);

    const marks = document.querySelectorAll("mark");
    expect([...marks].map((m) => m.textContent)).toEqual(["Zeppelin", "zeppelin"]);
    // Snippet text is never parsed as markup.
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(/onerror=alert/)).toBeInTheDocument();
    // Untitled conversation, spoken badge, speaker labels.
    expect(screen.getByText("Adsız sohbet")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Sesli" })).toBeInTheDocument();
    expect(screen.getByText(/Friday:/)).toBeInTheDocument();
    expect(screen.getByText(/Sen:/)).toBeInTheDocument();
  });

  it("opens the chosen conversation and clears the box", async () => {
    mockFetch(() => json(response()));
    const { input, onSelect } = renderSearch();
    await userEvent.type(input, "zeppelin");
    await userEvent.click(await screen.findByRole("button", { name: /Tatil/ }));
    expect(onSelect).toHaveBeenCalledWith("c-tatil");
    expect(input).toHaveValue("");
  });

  it("shows the empty state", async () => {
    mockFetch(() => json(response({ results: [] })));
    const { input } = renderSearch();
    await userEvent.type(input, "yokböyle");
    expect(await screen.findByText("Eşleşen mesaj yok.")).toBeInTheDocument();
  });

  it("shows an error, including the throttle", async () => {
    mockFetch(() => json({ detail: "Request was throttled.", code: "throttled" }, 429));
    const { input } = renderSearch();
    await userEvent.type(input, "zeppelin");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("caps the input at 200 characters and Escape clears it", async () => {
    mockFetch(() => json(response()));
    const { input } = renderSearch();
    expect(input).toHaveAttribute("maxLength", "200");
    await userEvent.type(input, "zeppelin");
    await userEvent.keyboard("{Escape}");
    expect(input).toHaveValue("");
  });

  it("disables results while the chat is busy", async () => {
    mockFetch(() => json(response()));
    const { input, onSelect } = renderSearch(vi.fn(), true);
    await userEvent.type(input, "zeppelin");
    const button = await screen.findByRole("button", { name: /Tatil/ });
    expect(button).toBeDisabled();
    await userEvent.click(button);
    expect(onSelect).not.toHaveBeenCalled();
  });
});

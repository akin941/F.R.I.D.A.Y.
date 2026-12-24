import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApprovalInbox } from "@/components/approvals/ApprovalInbox";
import {
  W1,
  W2,
  approvalRequest,
  implementSummary,
  inboxResponse,
  jsonResponse,
  pushSummary,
} from "@/components/approvals/test-fixtures";
import { calledWith, cancelDialog, confirmInDialog, findConfirmDialog } from "@/test/confirm";
import { renderWithClient } from "@/test/render";
import { setDocumentHidden } from "@/test/visibility";

const { workspacesHolder } = vi.hoisted(() => ({
  workspacesHolder: {
    current: [] as { id: string; name: string; type: "personal" | "company"; role: string }[],
  },
}));

vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({
    activeWorkspace: workspacesHolder.current[0] ?? null,
    workspaces: workspacesHolder.current,
  }),
}));

function inboxCalls(fetchMock: { mock: { calls: unknown[][] } }): URL[] {
  return fetchMock.mock.calls
    .map(([input]) => String(input))
    .filter((input) => input.startsWith("/api/approvals/requests?"))
    .map((input) => new URL(input, "http://localhost"));
}

describe("ApprovalInbox", () => {
  beforeEach(() => {
    workspacesHolder.current = [W1, W2];
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("lists every firm's requests on one screen, each labeled with its workspace", async () => {
    const fetchMock = vi.fn(async (input: string) =>
      inboxResponse(input, [
        approvalRequest({ id: "r1", workspace: "w1" }),
        approvalRequest({ id: "r2", workspace: "w2", tool_name: "harness_push" }),
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);

    renderWithClient(<ApprovalInbox />);

    const first = await screen.findByTestId("approval-r1");
    expect(within(first).getByText("Kişisel")).toBeInTheDocument();
    expect(within(screen.getByTestId("approval-r2")).getByText("Acme")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /Bekleyenler \(2\)/ })).toBeInTheDocument();
    // One cross-workspace query per section, not one per workspace.
    expect(inboxCalls(fetchMock).map((url) => url.search)).toEqual([
      "?scope=all&status=pending&limit=50",
      "?scope=all&status=decided&limit=50",
    ]);
  });

  it("labels a row of an unknown workspace instead of dropping it", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: string) => inboxResponse(input, [approvalRequest({ workspace: "w9" })])));
    renderWithClient(<ApprovalInbox />);
    expect(await screen.findByText("Bilinmeyen çalışma alanı")).toBeInTheDocument();
    // No membership role known -> no decision controls.
    expect(screen.queryByRole("button", { name: "Onayla" })).not.toBeInTheDocument();
  });

  it("shows decision controls per workspace role (owner/admin only)", async () => {
    workspacesHolder.current = [W1, { ...W2, role: "member" }];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) =>
        inboxResponse(input, [
          approvalRequest({ id: "r1", workspace: "w1" }),
          approvalRequest({ id: "r2", workspace: "w2" }),
        ]),
      ),
    );

    renderWithClient(<ApprovalInbox />);

    const mine = await screen.findByTestId("approval-r1");
    expect(within(mine).getByRole("button", { name: "Onayla" })).toBeInTheDocument();
    const member = screen.getByTestId("approval-r2");
    expect(within(member).queryByRole("button", { name: "Onayla" })).not.toBeInTheDocument();
    expect(within(member).queryByRole("button", { name: "Reddet" })).not.toBeInTheDocument();
  });

  it("sends every filter server-side and can clear them", async () => {
    const fetchMock = vi.fn(async (input: string) => inboxResponse(input, []));
    vi.stubGlobal("fetch", fetchMock);

    renderWithClient(<ApprovalInbox />);
    await screen.findByText("Karar bekleyen bir şey yok.");

    async function pick(filter: string, option: string) {
      await userEvent.click(screen.getByRole("combobox", { name: filter }));
      await userEvent.click(await screen.findByRole("option", { name: option }));
    }
    await pick("Durum filtresi", "Onaylandı");
    await pick("Araç filtresi", "Gönderim onayı (Kapı B)");
    await pick("Çalışma alanı filtresi", "Acme");
    await pick("Kaynak filtresi", "Harness");
    await pick("Kanal filtresi", "Sistem");

    await waitFor(() => {
      const last = inboxCalls(fetchMock).at(-1)!;
      expect(Object.fromEntries(last.searchParams)).toEqual({
        scope: "all",
        status: "approved",
        tool: "harness_push",
        workspace: "w2",
        origin: "harness",
        requested_channel: "system",
        limit: "50",
      });
    });
    // A decided-status filter shows only the history section.
    expect(screen.queryByRole("heading", { name: /Bekleyenler/ })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Filtreleri temizle" }));
    await waitFor(() =>
      expect(inboxCalls(fetchMock).at(-1)!.search).toBe("?scope=all&status=decided&limit=50"),
    );
  });

  it("hides the workspace filter when there is only one workspace", async () => {
    workspacesHolder.current = [W1];
    vi.stubGlobal("fetch", vi.fn(async (input: string) => inboxResponse(input, [])));
    renderWithClient(<ApprovalInbox />);
    await screen.findByText("Karar bekleyen bir şey yok.");
    expect(
      screen.queryByRole("combobox", { name: "Çalışma alanı filtresi" }),
    ).not.toBeInTheDocument();
  });

  it("approves only through the decision dialog, which states the consequence", async () => {
    const pending = approvalRequest({
      tool_name: "harness_push",
      display_summary: pushSummary({ branch_name: "harness/p3-abc" }),
    });
    let current = pending;
    const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
      if (init?.method === "POST" && input.endsWith("/approve")) {
        current = { ...pending, status: "approved", decided_by: "u1" };
        return jsonResponse(current);
      }
      return inboxResponse(input, [current]);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithClient(<ApprovalInbox />);
    await screen.findByTestId("approval-r1");
    await userEvent.click(screen.getByRole("button", { name: "Onayla" }));

    const dialog = await findConfirmDialog();
    expect(dialog).toHaveTextContent("“harness/p3-abc” dalı kayıtlı uzak depoya gönderilir");
    expect(dialog).toHaveTextContent("Gönderim onayı (Kapı B) — Kişisel");
    await cancelDialog();
    expect(calledWith(fetchMock, "POST", "/api/approvals/requests/r1/approve")).toBe(false);

    await userEvent.click(screen.getByRole("button", { name: "Onayla" }));
    await confirmInDialog("Evet, onayla");
    await waitFor(() =>
      expect(
        within(screen.getByTestId("approval-r1")).getByText("Onaylandı", {
          selector: "[data-slot=badge]",
        }),
      ).toBeInTheDocument(),
    );
    expect(calledWith(fetchMock, "POST", "/api/approvals/requests/r1/approve")).toBe(true);
  });

  it("rejects only after confirmation, and reports a refusal inside the dialog", async () => {
    const pending = approvalRequest();
    let current = pending;
    let expired = true;
    const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
      if (init?.method === "POST" && input.endsWith("/reject")) {
        if (expired) {
          return jsonResponse({ detail: "This request has expired.", code: "approval.expired" }, 400);
        }
        current = { ...pending, status: "rejected", decided_by: "u1" };
        return jsonResponse(current);
      }
      return inboxResponse(input, [current]);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithClient(<ApprovalInbox />);
    await screen.findByTestId("approval-r1");
    await userEvent.click(screen.getByRole("button", { name: "Reddet" }));
    const dialog = await findConfirmDialog();
    expect(dialog).toHaveTextContent("Reddedersen dışa aktarma çalışmaz");
    expect(calledWith(fetchMock, "POST", "/api/approvals/requests/r1/reject")).toBe(false);

    await confirmInDialog("Evet, reddet");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Bu onay isteğinin süresi doldu.",
    );
    expect(screen.queryByText("This request has expired.")).not.toBeInTheDocument();

    expired = false;
    await confirmInDialog("Evet, reddet");
    await waitFor(() =>
      expect(within(screen.getByTestId("approval-r1")).getByText("Reddedildi")).toBeInTheDocument(),
    );
  });

  it("shows an expiry countdown for a pending request", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-09-27T10:00:00Z"));
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => inboxResponse(input, [approvalRequest({ expires_at: "2026-09-27T12:30:00Z" })])),
    );

    renderWithClient(<ApprovalInbox />);

    expect(await screen.findByText("Karar için kalan süre: 2 sa 30 dk")).toBeInTheDocument();
  });

  it("says a pending request past its expiry can no longer be decided", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => inboxResponse(input, [approvalRequest({ expires_at: "2020-01-01T00:00:00Z" })])),
    );
    renderWithClient(<ApprovalInbox />);
    expect(await screen.findByText("Süresi doldu — artık karar verilemez.")).toBeInTheDocument();
  });

  it("links every card to its routed detail", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: string) => inboxResponse(input, [approvalRequest({ id: "r1" })])));
    renderWithClient(<ApprovalInbox />);
    expect(await screen.findByRole("link", { name: "Obsidian vault dışa aktarımı" })).toHaveAttribute(
      "href",
      "/approvals/r1",
    );
  });

  it("navigates with j/k only -- no single-key decision", async () => {
    const fetchMock = vi.fn(async (input: string) =>
      inboxResponse(input, [
        approvalRequest({ id: "r1" }),
        approvalRequest({ id: "r2", tool_name: "harness_push" }),
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);

    renderWithClient(<ApprovalInbox />);
    await screen.findByTestId("approval-r2");
    const first = within(screen.getByTestId("approval-r1")).getByRole("link");
    const second = within(screen.getByTestId("approval-r2")).getByRole("link");

    await userEvent.keyboard("j");
    expect(first).toHaveFocus();
    await userEvent.keyboard("j");
    expect(second).toHaveFocus();
    await userEvent.keyboard("k");
    expect(first).toHaveFocus();

    await userEvent.keyboard("ayrn");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(calledWith(fetchMock, "POST", "/api/approvals/requests/r1/approve")).toBe(false);
    expect(calledWith(fetchMock, "POST", "/api/approvals/requests/r1/reject")).toBe(false);
  });

  it("renders the run status for an approved request (vault export counters)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) =>
        inboxResponse(input, [
          approvalRequest({
            status: "approved",
            decided_by: "u1",
            decided_at: "2026-07-09T01:00:00Z",
            execution: {
              status: "succeeded",
              error_type: "",
              error_message: "",
              written_count: 3,
              updated_count: 1,
              removed_count: 0,
              retry_count: 0,
            },
          }),
        ]),
      ),
    );

    renderWithClient(<ApprovalInbox />);

    expect(await screen.findByText(/Çalışma durumu: Başarılı/)).toBeInTheDocument();
    expect(screen.getByText(/3 yazıldı, 1 güncellendi, 0 silindi/)).toBeInTheDocument();
  });

  it("maps a harness execution to Turkish job labels and never prints vault counters", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) =>
        inboxResponse(input, [
          approvalRequest({
            tool_name: "harness_push",
            status: "approved",
            decided_by: "u1",
            execution: {
              status: "failed",
              failure_reason: "push_failed",
              produced_commit_sha: "abc",
              push_result: { pushed: false, error: "remote rejected" },
            },
          }),
        ]),
      ),
    );

    renderWithClient(<ApprovalInbox />);

    expect(
      await screen.findByText("İş durumu: Başarısız — Gönderim (push) başarısız"),
    ).toBeInTheDocument();
    const detailText = screen.getByText("remote rejected");
    expect(detailText.tagName).toBe("PRE");
    expect(detailText.closest("details")).not.toHaveAttribute("open");
    expect(screen.queryByText(/yazıldı/)).not.toBeInTheDocument();
    expect(screen.getByText("Bu istek için özet bilgisi yok.")).toBeInTheDocument();
  });

  it("renders Gate A from its display summary with a link to the job", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) =>
        inboxResponse(input, [
          approvalRequest({
            tool_name: "harness_implement",
            workspace: "w2",
            display_summary: implementSummary(),
          }),
        ]),
      ),
    );

    renderWithClient(<ApprovalInbox />);

    expect(await screen.findByText("Add a health endpoint")).toBeInTheDocument();
    expect(screen.getByText("git@example.test:me/friday.git")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Uygulama işini aç" })).toHaveAttribute(
      "href",
      "/harness/implementations/ij1?workspace=w2",
    );
  });

  it("polls silently until an in-flight execution reaches a terminal status", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const execution = {
      status: "pending" as const,
      error_type: "",
      error_message: "",
      written_count: 0,
      updated_count: 0,
      removed_count: 0,
      retry_count: 0,
    };
    const decided = approvalRequest({ status: "approved", decided_by: "u1", execution });
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => {
        if (input.includes("status=pending")) return inboxResponse(input, []);
        calls += 1;
        return inboxResponse(input, [
          calls === 1 ? decided : { ...decided, execution: { ...execution, status: "succeeded" } },
        ]);
      }),
    );

    renderWithClient(<ApprovalInbox />);
    expect(await screen.findByText(/Çalışma durumu: Çalışması bekleniyor/)).toBeInTheDocument();

    await vi.advanceTimersByTimeAsync(3000);
    expect(await screen.findByText(/Çalışma durumu: Başarılı/)).toBeInTheDocument();
    const callsAtTerminal = calls;
    await vi.advanceTimersByTimeAsync(60_000);
    expect(calls).toBe(callsAtTerminal);
  });

  it("refreshes a pending request slowly, and never while the tab is hidden", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => {
        if (input.includes("status=pending")) calls += 1;
        return inboxResponse(input, [approvalRequest()]);
      }),
    );

    try {
      renderWithClient(<ApprovalInbox />);
      await screen.findByTestId("approval-r1");

      await vi.advanceTimersByTimeAsync(29_000);
      expect(calls).toBe(1);
      await vi.advanceTimersByTimeAsync(1_000);
      expect(calls).toBe(2);

      act(() => setDocumentHidden(true));
      await vi.advanceTimersByTimeAsync(60_000);
      expect(calls).toBe(2);
    } finally {
      setDocumentHidden(false);
    }
  });

  it("shows the load error instead of an empty inbox", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ code: "permission_denied" }, 403)));
    renderWithClient(<ApprovalInbox />);
    // One per section: neither may read as "none".
    expect(await screen.findAllByText("Onay istekleri yüklenemedi.")).toHaveLength(2);
    expect(screen.queryByText("Karar bekleyen bir şey yok.")).not.toBeInTheDocument();
  });

  describe("paging", () => {
    function rows(prefix: string, count: number, status: "pending" | "approved") {
      return Array.from({ length: count }, (_, index) =>
        approvalRequest({
          id: `${prefix}${index}`,
          status,
          created_at: new Date(Date.UTC(2026, 6, 9) - index * 60_000).toISOString(),
        }),
      );
    }
    const pendingSection = () => screen.getByRole("region", { name: /Bekleyenler/ });
    const historySection = () => screen.getByRole("region", { name: "Karara bağlananlar" });
    const more = (section: HTMLElement) =>
      within(section).getByRole("button", { name: "Daha fazla göster" });
    const titleLink = (id: string) => within(screen.getByTestId(`approval-${id}`)).getByRole("link");

    it("counts every pending request and can reach all of them", async () => {
      const all = rows("p", 120, "pending");
      const fetchMock = vi.fn(async (input: string) => inboxResponse(input, all));
      vi.stubGlobal("fetch", fetchMock);
      renderWithClient(<ApprovalInbox />);

      expect(await screen.findByRole("heading", { name: "Bekleyenler (120)" })).toBeInTheDocument();
      expect(screen.queryByTestId("approval-p50")).not.toBeInTheDocument();
      expect(within(pendingSection()).getByText("70 istek daha var.")).toBeInTheDocument();

      await userEvent.click(more(pendingSection()));
      expect(await screen.findByTestId("approval-p99")).toBeInTheDocument();
      expect(titleLink("p50")).toHaveFocus();
      expect(within(pendingSection()).getByText("20 istek daha var.")).toBeInTheDocument();

      await userEvent.click(more(pendingSection()));
      expect(await screen.findByTestId("approval-p119")).toBeInTheDocument();
      // The button is gone, and focus is on the first new card, not lost.
      expect(titleLink("p100")).toHaveFocus();
      expect(within(pendingSection()).queryByRole("button", { name: "Daha fazla göster" })).toBeNull();
      expect(within(pendingSection()).getByText("Hepsi gösteriliyor.")).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Bekleyenler (120)" })).toBeInTheDocument();
      expect(new Set(all.map((r) => r.id)).size).toBe(
        within(pendingSection()).getAllByRole("link").length,
      );
    }, 20_000);

    it("shows an old pending request whatever the number of newer decisions", async () => {
      const decided = rows("d", 60, "approved");
      const old = approvalRequest({ id: "old", created_at: "2026-07-01T00:00:00Z" });
      vi.stubGlobal("fetch", vi.fn(async (input: string) => inboxResponse(input, [...decided, old])));
      renderWithClient(<ApprovalInbox />);

      expect(await screen.findByTestId("approval-old")).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Bekleyenler (1)" })).toBeInTheDocument();
      await userEvent.click(more(historySection()));
      expect(await screen.findByTestId("approval-d59")).toBeInTheDocument();
      // One page never ends with "everything is shown".
      expect(within(pendingSection()).queryByText("Hepsi gösteriliyor.")).toBeNull();
    }, 20_000);

    it("says it is loading, and a second press sends nothing", async () => {
      const all = rows("d", 60, "approved");
      let release = () => {};
      const fetchMock = vi.fn(async (input: string) => {
        if (input.includes("before=")) await new Promise<void>((resolve) => (release = resolve));
        return inboxResponse(input, all);
      });
      vi.stubGlobal("fetch", fetchMock);
      renderWithClient(<ApprovalInbox />);
      await screen.findByTestId("approval-d0");

      await userEvent.click(more(historySection()));
      const busy = await screen.findByRole("button", { name: "Yükleniyor…" });
      expect(busy).toHaveAttribute("aria-disabled", "true");
      expect(busy).toHaveFocus();
      await userEvent.click(busy);
      expect(inboxCalls(fetchMock).filter((url) => url.searchParams.has("before"))).toHaveLength(1);

      // The owner moves on while it loads: focus is not taken back.
      titleLink("d3").focus();
      await act(async () => release());
      expect(await screen.findByTestId("approval-d59")).toBeInTheDocument();
      expect(titleLink("d3")).toHaveFocus();
    }, 20_000);

    it("keeps the loaded rows when the next page fails, and the button tries again", async () => {
      const all = rows("p", 60, "pending");
      let failing = true;
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string) =>
          failing && input.includes("before=")
            ? jsonResponse({ code: "server_error" }, 500)
            : inboxResponse(input, all),
        ),
      );
      renderWithClient(<ApprovalInbox />);
      await screen.findByTestId("approval-p0");

      await userEvent.click(more(pendingSection()));
      expect(await within(pendingSection()).findByText("Devamı yüklenemedi.")).toBeInTheDocument();
      expect(screen.getByTestId("approval-p49")).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Bekleyenler (60)" })).toBeInTheDocument();
      expect(more(pendingSection())).toHaveFocus();

      failing = false;
      await userEvent.click(more(pendingSection()));
      expect(await screen.findByTestId("approval-p59")).toBeInTheDocument();
      expect(screen.queryByText("Devamı yüklenemedi.")).not.toBeInTheDocument();
    }, 20_000);

    it("starts a new filter from its first page", async () => {
      const all = rows("p", 60, "pending");
      const fetchMock = vi.fn(async (input: string) => inboxResponse(input, all));
      vi.stubGlobal("fetch", fetchMock);
      renderWithClient(<ApprovalInbox />);
      await screen.findByTestId("approval-p0");
      await userEvent.click(more(pendingSection()));
      await screen.findByTestId("approval-p59");

      await userEvent.click(screen.getByRole("combobox", { name: "Kaynak filtresi" }));
      await userEvent.click(await screen.findByRole("option", { name: "Harness" }));
      await waitFor(() => expect(screen.queryByTestId("approval-p59")).not.toBeInTheDocument());
      expect(await screen.findByTestId("approval-p49")).toBeInTheDocument();
      const filtered = inboxCalls(fetchMock).filter((url) => url.searchParams.has("origin"));
      expect(filtered.length).toBeGreaterThan(0);
      expect(filtered.every((url) => !url.searchParams.has("before"))).toBe(true);
    }, 20_000);

    it("a failed section shows its own error beside the other's rows", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string) =>
          input.includes("status=pending")
            ? jsonResponse({ code: "server_error" }, 500)
            : inboxResponse(input, rows("d", 1, "approved")),
        ),
      );
      renderWithClient(<ApprovalInbox />);
      expect(await screen.findByTestId("approval-d0")).toBeInTheDocument();
      expect(
        await within(pendingSection()).findByText("Onay istekleri yüklenemedi."),
      ).toBeInTheDocument();
      expect(screen.queryByText("Karar bekleyen bir şey yok.")).not.toBeInTheDocument();
    });

    it("a decision lowers the total by one and moves the card to the history", async () => {
      let all = rows("p", 60, "pending");
      let frozen = false;
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string, init?: RequestInit) => {
          if (init?.method === "POST") {
            const updated = { ...all[0]!, status: "approved" as const };
            all = [updated, ...all.slice(1)];
            frozen = true;
            return jsonResponse(updated);
          }
          // The refetches after the decision never answer: this is the
          // cache update alone.
          if (frozen) await new Promise(() => {});
          return inboxResponse(input, all);
        }),
      );
      renderWithClient(<ApprovalInbox />);
      const card = await screen.findByTestId("approval-p0");
      await userEvent.click(within(card).getByRole("button", { name: "Onayla" }));
      await confirmInDialog("Evet, onayla");
      expect(await within(historySection()).findByTestId("approval-p0")).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Bekleyenler (59)" })).toBeInTheDocument();
      expect(within(pendingSection()).getByText("10 istek daha var.")).toBeInTheDocument();
    }, 20_000);

    it("reloads the history when the last pending request is decided elsewhere", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let row = approvalRequest();
      let pendingCalls = 0;
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string) => {
          if (input.includes("status=decided")) {
            // A history poll that raced the decision answers as of just
            // before it.
            return inboxResponse(input, pendingCalls < 2 ? [] : [row]);
          }
          pendingCalls += 1;
          return inboxResponse(input, [row]);
        }),
      );
      renderWithClient(<ApprovalInbox />);
      await screen.findByTestId("approval-r1");
      row = { ...row, status: "rejected" };
      await act(async () => {
        await vi.advanceTimersByTimeAsync(31_000);
      });
      expect(await within(historySection()).findByTestId("approval-r1")).toBeInTheDocument();
      expect(screen.getByText("Karar bekleyen bir şey yok.")).toBeInTheDocument();
    });
  });
});

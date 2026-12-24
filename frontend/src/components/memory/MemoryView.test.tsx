import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryView } from "@/components/memory/MemoryView";
import type { ApiMemory } from "@/types/api";
import { tr } from "@/lib/i18n/tr";
import { calledWith, cancelDialog, confirmInDialog, findConfirmDialog } from "@/test/confirm";

const { workspaceHolder } = vi.hoisted(() => ({
  workspaceHolder: { current: { id: "w1", name: "Alice", type: "personal", role: "owner" } } as {
    current: { id: string; name: string; type: "personal" | "company"; role: string };
  },
}));

vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({ activeWorkspace: workspaceHolder.current }),
}));

function memory(overrides: Partial<ApiMemory> = {}): ApiMemory {
  return {
    id: "m1",
    workspace: "w1",
    memory_type: "preference",
    sensitivity: "normal",
    status: "approved",
    source: "user_created",
    title: "Coffee",
    content: "Drinks coffee black.",
    created_by: "u1",
    source_conversation: null,
    created_at: "2026-07-06T00:00:00Z",
    updated_at: "2026-07-06T00:00:00Z",
    ...overrides,
  };
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status });
}

describe("MemoryView", () => {
  beforeEach(() => {
    workspaceHolder.current = { id: "w1", name: "Alice", type: "personal", role: "owner" };
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("links to Tanışalım", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse([])));
    render(<MemoryView />);
    expect(await screen.findByRole("link", { name: "Tanışalım" })).toHaveAttribute(
      "href",
      "/tanisalim",
    );
  });

  it("loads and renders the pending inbox and the memory list", async () => {
    const pending = memory({ id: "p1", status: "pending_approval", source: "ai_suggested" });
    const approved = memory({ id: "a1", title: "Tea" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([pending, approved])),
    );

    render(<MemoryView />);

    expect(await screen.findByText("Onay bekleyenler (1)")).toBeInTheDocument();
    expect(screen.getByText("Coffee")).toBeInTheDocument();
    expect(screen.getByText("Tea")).toBeInTheDocument();
  });

  it("approves a pending memory and moves it out of the inbox", async () => {
    const pending = memory({ id: "p1", status: "pending_approval", source: "ai_suggested" });
    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async (input) => {
        if (input.includes("/approve")) {
          return jsonResponse({ ...pending, status: "approved" });
        }
        return jsonResponse([pending]);
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<MemoryView />);
    await screen.findByText("Coffee");

    const approveButton = screen.getByRole("button", { name: "Onayla" });
    await userEvent.click(approveButton);

    await waitFor(() => {
      expect(screen.getByText("Onay bekleyenler")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Onayla" })).not.toBeInTheDocument();
    });
    const [url, options] = fetchMock.mock.calls.find(([u]) =>
      String(u).includes("/approve"),
    ) as [string, RequestInit];
    expect(url).toBe("/api/memories/p1/approve");
    expect(options.method).toBe("POST");
  });

  it("rejects a pending memory only after confirmation", async () => {
    const pending = memory({ id: "p1", status: "pending_approval", source: "ai_suggested" });
    const fetchMock = vi.fn(async (input: string) => {
      if (input.includes("/reject")) {
        return jsonResponse({ ...pending, status: "rejected" });
      }
      return jsonResponse([pending]);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<MemoryView />);
    await screen.findByText("Coffee");
    await userEvent.click(screen.getByRole("button", { name: "Reddet" }));
    expect(await findConfirmDialog()).toHaveTextContent("“Coffee” hafızaya eklenmez");
    await cancelDialog();
    expect(calledWith(fetchMock, "POST", "/api/memories/p1/reject")).toBe(false);

    await userEvent.click(screen.getByRole("button", { name: "Reddet" }));
    await confirmInDialog("Evet, reddet");

    await waitFor(() => {
      expect(screen.getByText("İncelemeyi bekleyen bir şey yok.")).toBeInTheDocument();
    });
  });

  it("creates a new memory and shows it in the list", async () => {
    const created = memory({ id: "new1", title: "New fact", content: "A fact." });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/memories") {
          return jsonResponse(created, 201);
        }
        return jsonResponse([]);
      }),
    );

    render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");

    await userEvent.click(screen.getByRole("button", { name: "Yeni not" }));
    await userEvent.type(screen.getByLabelText("Başlık"), "New fact");
    await userEvent.type(screen.getByLabelText("İçerik"), "A fact.");
    await userEvent.click(screen.getByRole("button", { name: "Not oluştur" }));

    expect(await screen.findByText("New fact")).toBeInTheDocument();
  });

  it("edits an approved memory", async () => {
    const approved = memory();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "PATCH") {
          return jsonResponse({ ...approved, title: "Coffee (edited)" });
        }
        return jsonResponse([approved]);
      }),
    );

    render(<MemoryView />);
    await screen.findByText("Coffee");
    await userEvent.click(screen.getByRole("button", { name: "Düzenle" }));

    const titleInput = screen.getByLabelText("Başlık") as HTMLInputElement;
    await userEvent.clear(titleInput);
    await userEvent.type(titleInput, "Coffee (edited)");
    await userEvent.click(screen.getByRole("button", { name: "Kaydet" }));

    expect(await screen.findByText("Coffee (edited)")).toBeInTheDocument();
  });

  it("forgets a cancelled edit", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse([memory()])));
    render(<MemoryView />);
    await userEvent.click(await screen.findByRole("button", { name: "Düzenle" }));
    await userEvent.type(screen.getByLabelText("Başlık"), " with milk");
    await userEvent.click(screen.getByRole("button", { name: "İptal" }));
    await userEvent.click(screen.getByRole("button", { name: "Düzenle" }));
    expect(screen.getByLabelText("Başlık")).toHaveValue("Coffee");
  });

  it("forgets an approved memory only after confirmation", async () => {
    const approved = memory();
    const fetchMock = vi.fn(async (input: string) => {
      if (input.includes("/forget")) {
        return jsonResponse({ ...approved, status: "archived" });
      }
      return jsonResponse([approved]);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<MemoryView />);
    await screen.findByText("Coffee");
    await userEvent.click(screen.getByRole("button", { name: "Unut" }));
    expect(await findConfirmDialog()).toHaveTextContent("“Coffee” arşivlenir");
    expect(calledWith(fetchMock, "POST", `/api/memories/${approved.id}/forget`)).toBe(false);
    await confirmInDialog("Evet, unut");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Geri yükle" })).toBeInTheDocument();
    });
  });

  it("restores an archived memory", async () => {
    const archived = memory({ status: "archived" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => {
        if (input.includes("/restore")) {
          return jsonResponse({ ...archived, status: "approved" });
        }
        return jsonResponse([archived]);
      }),
    );

    render(<MemoryView />);
    await screen.findByText("Coffee");
    await userEvent.click(screen.getByRole("button", { name: "Geri yükle" }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Unut" })).toBeInTheDocument();
    });
  });

  it("hard-deletes a rejected memory only after confirmation", async () => {
    const rejected = memory({ status: "rejected" });
    const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
      if (init?.method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      return jsonResponse([rejected]);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<MemoryView />);
    await screen.findByText("Coffee");
    await userEvent.click(screen.getByRole("button", { name: "Sil" }));
    expect(await findConfirmDialog()).toHaveTextContent("geri alınamaz");
    expect(calledWith(fetchMock, "DELETE", `/api/memories/${rejected.id}`)).toBe(false);
    await confirmInDialog("Evet, kalıcı olarak sil");

    await waitFor(() => {
      expect(screen.queryByText("Coffee")).not.toBeInTheDocument();
    });
  });

  it("opens the export endpoint for the active workspace", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([])),
    );
    const openMock = vi.fn();
    vi.stubGlobal("open", openMock);

    render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");
    await userEvent.click(screen.getByRole("button", { name: "Dışa aktar" }));

    expect(openMock).toHaveBeenCalledWith("/api/memories/export?workspace=w1", "_blank");
  });

  it("creates a vault export approval request and shows the plain-language success notice", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/approvals/requests") {
          return jsonResponse({ id: "req1", tool_name: "vault_export", status: "pending" }, 201);
        }
        return jsonResponse([]);
      }),
    );

    render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");
    await userEvent.click(screen.getByRole("button", { name: "Obsidian vault'a aktar" }));

    expect(
      await screen.findByText(
        "İstek oluşturuldu. Çalışmadan önce başka bir çalışma alanı yöneticisinin onayı gerekiyor.",
      ),
    ).toBeInTheDocument();
  });

  it("shows an error notice when the vault export request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/approvals/requests") {
          return jsonResponse(
            { detail: "OBSIDIAN_VAULT_PATH is not configured.", code: "approval.invalid_transition" },
            400,
          );
        }
        return jsonResponse([]);
      }),
    );

    render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");
    await userEvent.click(screen.getByRole("button", { name: "Obsidian vault'a aktar" }));

    expect(
      await screen.findByText("Bu onay isteği artık bu işleme uygun değil."),
    ).toBeInTheDocument();
    expect(screen.queryByText("OBSIDIAN_VAULT_PATH is not configured.")).not.toBeInTheDocument();
  });

  it("disables the vault export button while a request is in flight, to avoid duplicate submissions", async () => {
    let resolvePost: ((response: Response) => void) | undefined;
    const postPending = new Promise<Response>((resolve) => {
      resolvePost = resolve;
    });
    const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
      if (init?.method === "POST" && input === "/api/approvals/requests") {
        return postPending;
      }
      return jsonResponse([]);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");
    const button = screen.getByRole("button", { name: "Obsidian vault'a aktar" });
    await userEvent.click(button);
    // A second click while the first POST is still in flight (Codex review,
    // branch 4: double-clicking created duplicate approval requests).
    await userEvent.click(button);

    expect(button).toBeDisabled();
    resolvePost?.(jsonResponse({ id: "req1", tool_name: "vault_export", status: "pending" }, 201));
    await screen.findByText(
      "İstek oluşturuldu. Çalışmadan önce başka bir çalışma alanı yöneticisinin onayı gerekiyor.",
    );

    const postCalls = fetchMock.mock.calls.filter(
      ([, init]) => init?.method === "POST" && init?.body,
    );
    expect(postCalls).toHaveLength(1);
  });

  it("discards a vault export response for a workspace the user has already switched away from", async () => {
    let resolvePost: ((response: Response) => void) | undefined;
    const postPending = new Promise<Response>((resolve) => {
      resolvePost = resolve;
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/approvals/requests") {
          return postPending;
        }
        return jsonResponse([]);
      }),
    );

    const { rerender } = render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");
    await userEvent.click(screen.getByRole("button", { name: "Obsidian vault'a aktar" }));

    // The user switches away before workspace A's POST resolves.
    workspaceHolder.current = { id: "w2", name: "Acme", type: "company", role: "member" };
    rerender(<MemoryView />);

    resolvePost?.(jsonResponse({ id: "req1", tool_name: "vault_export", status: "pending" }, 201));
    await new Promise((resolve) => setTimeout(resolve, 10));

    // Workspace A's success notice must not appear on workspace B, and B's
    // button must not be left disabled by A's now-irrelevant request.
    expect(
      screen.queryByText(
        "İstek oluşturuldu. Çalışmadan önce başka bir çalışma alanı yöneticisinin onayı gerekiyor.",
      ),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Obsidian vault'a aktar" })).not.toBeDisabled();
  });

  it("closes an in-progress create draft on a workspace switch instead of letting it cross into the new workspace", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([])),
    );

    const { rerender } = render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");

    await userEvent.click(screen.getByRole("button", { name: "Yeni not" }));
    await userEvent.type(screen.getByLabelText("Başlık"), "Workspace A draft");
    expect(screen.getByLabelText("Başlık")).toHaveValue("Workspace A draft");

    workspaceHolder.current = { id: "w2", name: "Acme", type: "company", role: "member" };
    rerender(<MemoryView />);

    // The draft form must not survive the switch: neither its fields nor
    // the "creating" state should carry over into workspace w2.
    expect(screen.queryByLabelText("Başlık")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Yeni not" })).toBeInTheDocument();
  });

  it("discards a create response for a workspace the user has already switched away from", async () => {
    let resolveCreate: ((response: Response) => void) | undefined;
    const createPending = new Promise<Response>((resolve) => {
      resolveCreate = resolve;
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/memories") {
          return createPending;
        }
        return jsonResponse([]);
      }),
    );

    const { rerender } = render(<MemoryView />);
    await screen.findByText("İncelemeyi bekleyen bir şey yok.");
    await userEvent.click(screen.getByRole("button", { name: "Yeni not" }));
    await userEvent.type(screen.getByLabelText("Başlık"), "Workspace A draft");
    await userEvent.type(screen.getByLabelText("İçerik"), "Some content.");
    await userEvent.click(screen.getByRole("button", { name: "Not oluştur" }));

    // The user switches away before workspace A's create call resolves.
    workspaceHolder.current = { id: "w2", name: "Acme", type: "company", role: "member" };
    rerender(<MemoryView />);

    resolveCreate?.(jsonResponse(memory({ id: "late1", workspace: "w1", title: "Workspace A draft" }), 201));
    await new Promise((resolve) => setTimeout(resolve, 10));

    expect(screen.queryByText("Workspace A draft")).not.toBeInTheDocument();
  });

  describe("when the note changed after it was shown", () => {
    // Microseconds and an offset, as the backend writes them.
    const SHOWN = "2026-12-24T10:00:00.123456+03:00";
    const NOW = "2026-12-24T10:05:00.654321+03:00";

    /** A backend that keeps one row and compares the token, as the real one does. */
    function backend(row: ApiMemory, { reload = 200 } = {}) {
      const state = { row };
      const sent: { url: string; body: Record<string, unknown> }[] = [];
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string, init?: RequestInit) => {
          const { row } = state;
          if (!init?.method || init.method === "GET") {
            if (input.startsWith("/api/memories?")) return jsonResponse([row]);
            return input === `/api/memories/${row.id}`
              ? jsonResponse(reload === 200 ? row : {}, reload)
              : jsonResponse({}, 404);
          }
          const body = JSON.parse(init.body as string);
          sent.push({ url: input, body });
          if (body.seen_updated_at !== row.updated_at) {
            return jsonResponse({ detail: "changed", code: "memory.changed" }, 409);
          }
          const fields = { ...body, seen_updated_at: undefined };
          const action = input.split("/")[4];
          const status =
            action === "approve" ? "approved" : action === "reject" ? "rejected" : row.status;
          state.row = { ...row, ...fields, status, updated_at: "2026-12-24T11:00:00.000001+03:00" };
          return jsonResponse(state.row);
        }),
      );
      return { state, sent };
    }

    const proposal = (overrides: Partial<ApiMemory> = {}) =>
      memory({ status: "pending_approval", updated_at: SHOWN, ...overrides });

    it("approves nothing, shows the text as it is now, and the next click covers that", async () => {
      const { state, sent } = backend(proposal());
      render(<MemoryView />);
      await screen.findByText("Drinks coffee black.");
      state.row = { ...state.row, content: "Drinks tea.", updated_at: NOW };

      await userEvent.click(screen.getByRole("button", { name: "Onayla" }));
      expect(await screen.findByText(tr.memory.changed)).toBeInTheDocument();
      expect(screen.getByText("Drinks tea.")).toBeInTheDocument();
      expect(screen.queryByText("Drinks coffee black.")).not.toBeInTheDocument();
      expect(state.row.status).toBe("pending_approval");

      await userEvent.click(screen.getByRole("button", { name: "Onayla" }));
      expect(await screen.findByText("Onaylandı")).toBeInTheDocument();
      expect(screen.queryByText(tr.memory.changed)).not.toBeInTheDocument();
      // Sent back letter for letter.
      expect(sent).toEqual([
        { url: "/api/memories/m1/approve", body: { seen_updated_at: SHOWN } },
        { url: "/api/memories/m1/approve", body: { seen_updated_at: NOW } },
      ]);
    });

    it("keeps an edit being typed next to the current text, and the untouched fields follow it", async () => {
      const { state, sent } = backend(proposal());
      render(<MemoryView />);
      await userEvent.click(await screen.findByRole("button", { name: "Düzenle" }));
      await userEvent.clear(screen.getByLabelText("İçerik"));
      await userEvent.type(screen.getByLabelText("İçerik"), "Drinks espresso.");
      state.row = {
        ...state.row,
        title: "Hot drinks",
        content: "Drinks tea.",
        sensitivity: "private",
        updated_at: NOW,
      };

      await userEvent.click(screen.getByRole("button", { name: "Kaydet" }));
      const notice = await screen.findByRole("alert");
      expect(notice).toHaveTextContent(tr.memory.changedWhileEditing);
      expect(notice).toHaveTextContent("Hot drinks");
      expect(notice).toHaveTextContent("Drinks tea.");
      expect(notice).toHaveTextContent("Özel");
      expect(screen.getByLabelText("İçerik")).toHaveValue("Drinks espresso.");
      expect(screen.getByLabelText("Başlık")).toHaveValue("Hot drinks");
      expect(state.row.content).toBe("Drinks tea.");

      await userEvent.click(screen.getByRole("button", { name: "Kaydet" }));
      expect(await screen.findByText("Drinks espresso.")).toBeInTheDocument();
      expect(sent[1]!.body).toEqual({
        title: "Hot drinks",
        content: "Drinks espresso.",
        memory_type: "preference",
        // Marked private in the other tab; the old "normal" is not put back.
        sensitivity: "private",
        seen_updated_at: NOW,
      });
    });

    it("keeps the edit even when the note was approved elsewhere meanwhile", async () => {
      const { state } = backend(proposal());
      render(<MemoryView />);
      await userEvent.click(await screen.findByRole("button", { name: "Düzenle" }));
      await userEvent.type(screen.getByLabelText("İçerik"), " Always.");
      state.row = { ...state.row, status: "approved", updated_at: NOW };
      await userEvent.click(screen.getByRole("button", { name: "Kaydet" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("Onaylandı");
      expect(screen.getByLabelText("İçerik")).toHaveValue("Drinks coffee black. Always.");
      // Giving up puts the note where it belongs now.
      await userEvent.click(screen.getByRole("button", { name: "İptal" }));
      expect(screen.getByText("İncelemeyi bekleyen bir şey yok.")).toBeInTheDocument();
      expect(screen.getByText("Onaylandı")).toBeInTheDocument();
    });

    it("offers no save when the note was rejected elsewhere meanwhile", async () => {
      const { state, sent } = backend(proposal());
      render(<MemoryView />);
      await userEvent.click(await screen.findByRole("button", { name: "Düzenle" }));
      await userEvent.type(screen.getByLabelText("İçerik"), " Always.");
      state.row = { ...state.row, status: "rejected", updated_at: NOW };
      await userEvent.click(screen.getByRole("button", { name: "Kaydet" }));
      expect(await screen.findByRole("alert")).toHaveTextContent(tr.memory.closedWhileEditing);
      expect(screen.getByRole("button", { name: "Kaydet" })).toBeDisabled();
      expect(screen.getByLabelText("İçerik")).toHaveValue("Drinks coffee black. Always.");
      expect(sent).toHaveLength(1);
    });

    it("does not say that nothing happened when the lost answer was a yes", async () => {
      const { state } = backend(proposal());
      render(<MemoryView />);
      await screen.findByText("Drinks coffee black.");
      state.row = { ...state.row, status: "approved", updated_at: NOW };
      await userEvent.click(screen.getByRole("button", { name: "Onayla" }));
      expect(await screen.findByRole("alert")).toHaveTextContent(tr.memory.decided);
      expect(screen.getByText("Onaylandı")).toBeInTheDocument();
    });

    it.each([false, true])("a second refusal is a new alert (editing: %s)", async (editing) => {
      const { state } = backend(proposal());
      render(<MemoryView />);
      await screen.findByText("Drinks coffee black.");
      if (editing) await userEvent.click(screen.getByRole("button", { name: "Düzenle" }));
      const button = editing ? "Kaydet" : "Onayla";
      state.row = { ...state.row, updated_at: NOW };
      await userEvent.click(screen.getByRole("button", { name: button }));
      const first = await screen.findByRole("alert");
      state.row = { ...state.row, updated_at: "2026-12-24T10:06:00.000002+03:00" };
      await userEvent.click(screen.getByRole("button", { name: button }));
      await waitFor(() => expect(first).not.toBeInTheDocument());
      expect(screen.getByRole("alert")).toBeInTheDocument();
    });

    it("opens the form with the current text after a refused approval", async () => {
      const { state } = backend(proposal());
      render(<MemoryView />);
      await screen.findByText("Drinks coffee black.");
      state.row = { ...state.row, content: "Drinks tea.", updated_at: NOW };
      await userEvent.click(screen.getByRole("button", { name: "Onayla" }));
      await screen.findByText(tr.memory.changed);
      await userEvent.click(screen.getByRole("button", { name: "Düzenle" }));
      expect(screen.getByLabelText("İçerik")).toHaveValue("Drinks tea.");
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("rejects nothing either, and says so on the card", async () => {
      const { state } = backend(proposal());
      render(<MemoryView />);
      await screen.findByText("Drinks coffee black.");
      state.row = { ...state.row, content: "Drinks tea.", updated_at: NOW };
      await userEvent.click(screen.getByRole("button", { name: "Reddet" }));
      await confirmInDialog("Evet, reddet");
      await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
      expect(screen.getByText(tr.memory.changed)).toBeInTheDocument();
      expect(screen.getByText("Drinks tea.")).toBeInTheDocument();
      expect(state.row.status).toBe("pending_approval");
    });

    it("never takes the new token without having shown the new text", async () => {
      const { state, sent } = backend(proposal(), { reload: 500 });
      render(<MemoryView />);
      await screen.findByText("Drinks coffee black.");
      state.row = { ...state.row, content: "Drinks tea.", updated_at: NOW };
      for (let i = 1; i <= 2; i++) {
        await userEvent.click(screen.getByRole("button", { name: "Onayla" }));
        await waitFor(() => expect(sent).toHaveLength(i));
        expect(await screen.findByRole("alert")).toHaveTextContent(/Sayfayı yenileyip/);
      }
      expect(sent.map(({ body }) => body.seen_updated_at)).toEqual([SHOWN, SHOWN]);
      expect(state.row.status).toBe("pending_approval");
    });
  });
});

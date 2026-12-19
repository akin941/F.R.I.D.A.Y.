import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { KnowledgeView } from "@/components/knowledge/KnowledgeView";
import { tr } from "@/lib/i18n/tr";
import type { ApiKnowledgeDocument } from "@/types/api";
import { calledWith, confirmInDialog, findConfirmDialog } from "@/test/confirm";

const { workspaceHolder } = vi.hoisted(() => ({
  workspaceHolder: { current: { id: "w1", name: "Alice", type: "personal", role: "owner" } } as {
    current: { id: string; name: string; type: "personal" | "company"; role: string };
  },
}));

vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({ activeWorkspace: workspaceHolder.current, trashRetentionDays: 30 }),
}));

function document(overrides: Partial<ApiKnowledgeDocument> = {}): ApiKnowledgeDocument {
  return {
    id: "d1",
    workspace: "w1",
    source_type: "pasted_text",
    title: "Lantern mode",
    status: "ready",
    sensitivity: "normal",
    mime_type: "text/plain",
    byte_size: 42,
    source_url: "",
    error_message: "",
    created_by: "u1",
    created_at: "2026-07-08T00:00:00Z",
    updated_at: "2026-07-08T00:00:00Z",
    ...overrides,
  };
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status });
}

describe("KnowledgeView", () => {
  beforeEach(() => {
    workspaceHolder.current = { id: "w1", name: "Alice", type: "personal", role: "owner" };
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("loads and renders the document list", async () => {
    const ready = document({ id: "d1", title: "Lantern mode" });
    const failed = document({ id: "d2", title: "Broken upload", status: "failed", error_message: "Bad file." });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([ready, failed])),
    );

    render(<KnowledgeView />);

    expect(await screen.findByText("Lantern mode")).toBeInTheDocument();
    expect(screen.getByText("Broken upload")).toBeInTheDocument();
    expect(screen.getByText("Bad file.")).toBeInTheDocument();
  });

  it("creates a pasted-text document and shows it in the list", async () => {
    const created = document({ id: "new1", title: "New doc", status: "pending" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/knowledge/documents/pasted-text") {
          return jsonResponse(created, 201);
        }
        return jsonResponse([]);
      }),
    );

    render(<KnowledgeView />);
    await screen.findByText("Bu filtrelere uyan belge yok.");

    await userEvent.click(screen.getByRole("button", { name: "Yeni belge" }));
    await userEvent.type(screen.getByLabelText("Başlık"), "New doc");
    await userEvent.type(screen.getByLabelText("İçerik"), "Some content.");
    await userEvent.click(screen.getByRole("button", { name: "Belge oluştur" }));

    expect(await screen.findByText("New doc")).toBeInTheDocument();
  });

  it("creates a URL document without a content field", async () => {
    const created = document({ id: "new2", title: "Article", source_type: "url", status: "pending" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST" && input === "/api/knowledge/documents/url") {
          return jsonResponse(created, 201);
        }
        return jsonResponse([]);
      }),
    );

    render(<KnowledgeView />);
    await screen.findByText("Bu filtrelere uyan belge yok.");

    await userEvent.click(screen.getByRole("button", { name: "Yeni belge" }));
    await userEvent.click(screen.getByLabelText("Kaynak"));
    await userEvent.click(await screen.findByRole("option", { name: "URL'den" }));
    await userEvent.type(screen.getByLabelText("Başlık"), "Article");
    await userEvent.type(screen.getByLabelText("URL"), "https://example.com/a");
    await userEvent.click(screen.getByRole("button", { name: "Belge oluştur" }));

    expect(await screen.findByText("Article")).toBeInTheDocument();
  });

  describe("a PDF", () => {
    const save = tr.knowledge.save;
    const ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
    const PDF = new File(["%PDF-"], "Kira sözleşmesi.pdf", { type: "application/pdf" });

    /** A BFF with PDF support; `upload` and `save` answer those two calls. */
    function bff({
      pdfEnabled = true,
      upload = () => jsonResponse({ id: ID, label: PDF.name, truncated: true }, 201),
      store = () => jsonResponse({ document_id: "d9" }, 201),
    }: {
      pdfEnabled?: boolean;
      upload?: (init: RequestInit) => Response | Promise<Response>;
      store?: () => Response;
    } = {}) {
      const calls: string[] = [];
      const saves: unknown[] = [];
      let stored = false;
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string, init?: RequestInit) => {
          const call = `${init?.method ?? "GET"} ${input}`;
          if (call === "GET /api/attachments/status?workspace=w1") {
            return jsonResponse({ pdf_enabled: pdfEnabled, limits: { pdf_max_bytes: 100 } });
          }
          if (call.startsWith("GET /api/knowledge/documents?")) {
            return jsonResponse(stored ? [document({ id: "d9", title: "Kira" })] : []);
          }
          calls.push(call);
          if (call === "POST /api/attachments?workspace=w1") return upload(init!);
          if (call === `POST /api/attachments/${ID}/to-knowledge?workspace=w1`) {
            saves.push(JSON.parse(init!.body as string));
            const answer = store();
            stored = answer.ok;
            return answer;
          }
          if (call === `DELETE /api/attachments/${ID}?workspace=w1`) {
            return new Response(null, { status: 204 });
          }
          throw new Error(`unexpected ${call}`);
        }),
      );
      return { calls, saves };
    }

    async function openFileForm() {
      const view = render(<KnowledgeView />);
      await userEvent.click(screen.getByRole("button", { name: "Yeni belge" }));
      await userEvent.click(screen.getByLabelText("Kaynak"));
      await userEvent.click(await screen.findByRole("option", { name: "Dosya yükle" }));
      return view;
    }

    const fileInput = () => screen.getByLabelText<HTMLInputElement>("Dosya");

    async function pickPdf() {
      await waitFor(() => expect(fileInput().accept).toContain(".pdf"));
      await userEvent.upload(fileInput(), PDF);
    }

    it("is read as an attachment, then saved through the same dialog, private by default", async () => {
      const { calls, saves } = bff();
      await openFileForm();
      const status = screen.getByRole("status");
      expect(status).toBeEmptyDOMElement();
      expect(status).toHaveAttribute("aria-live", "polite");
      await pickPdf();
      // The form's own choice starts at "Normal": it must not apply to a PDF.
      expect(screen.queryByLabelText("Gizlilik")).not.toBeInTheDocument();
      expect(screen.getByText(tr.knowledge.pdf.hint(30))).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: tr.knowledge.pdf.next }));

      const dialog = await screen.findByRole("dialog", { name: save.title });
      expect(within(dialog).getByLabelText(save.titleLabel)).toHaveValue(PDF.name);
      expect(within(dialog).getByRole("radio", { name: "Özel" })).toBeChecked();
      expect(dialog).toHaveTextContent(save.truncated);
      await userEvent.click(within(dialog).getByRole("button", { name: save.submit }));

      expect(await screen.findByText("Kira")).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(screen.queryByLabelText("Dosya")).not.toBeInTheDocument();
      expect(saves).toEqual([{ title: PDF.name, sensitivity: "private", confirm_cloud: false }]);
      // The file itself served only this form.
      expect(calls.at(-1)).toBe(`DELETE /api/attachments/${ID}?workspace=w1`);
      expect(calls).toHaveLength(3);
      // Said politely, in a region that was there before; the form is gone, so
      // focus goes to the button that opened it.
      expect(status).toBeInTheDocument();
      expect(status).toHaveTextContent(tr.knowledge.pdf.stored);
      const open = screen.getByRole("button", { name: "Yeni belge" });
      await waitFor(() => expect(open).toHaveFocus());
      await userEvent.click(open);
      expect(status).toBeEmptyDOMElement();
    });

    it("keeps a typed title, and 'Vazgeç' stores nothing and drops the file", async () => {
      const { calls, saves } = bff();
      await openFileForm();
      await userEvent.type(screen.getByLabelText("Başlık"), "Kira 2026");
      await pickPdf();
      await userEvent.click(screen.getByRole("button", { name: tr.knowledge.pdf.next }));
      const dialog = await screen.findByRole("dialog");
      expect(within(dialog).getByLabelText(save.titleLabel)).toHaveValue("Kira 2026");
      await userEvent.click(within(dialog).getByRole("button", { name: tr.common.cancel }));
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      await waitFor(() => expect(fileInput()).toHaveFocus());
      expect(saves).toEqual([]);
      expect(calls.at(-1)).toBe(`DELETE /api/attachments/${ID}?workspace=w1`);
    });

    it.each([
      [{ code: "attachment_invalid", reason: "no_text" }, 400, tr.knowledge.pdf.noText],
      [
        { code: "attachment_invalid", reason: "encrypted" },
        400,
        tr.chat.attachments.invalidReasons.encrypted!,
      ],
      [{ code: "attachment_busy" }, 409, "Şu anda başka bir PDF okunuyor; birazdan tekrar dene."],
    ])("says why it could not be read: %j", async (body, status, message) => {
      const { saves } = bff({ upload: () => jsonResponse(body, status) });
      await openFileForm();
      await pickPdf();
      await userEvent.click(screen.getByRole("button", { name: tr.knowledge.pdf.next }));
      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: tr.knowledge.pdf.next })).toBeEnabled();
      expect(saves).toEqual([]);
    });

    it("stops an upload that is running when the workspace changes", async () => {
      let signal: AbortSignal | null | undefined;
      bff({
        upload: (init) => {
          signal = init.signal;
          return new Promise(() => undefined);
        },
      });
      const { rerender } = await openFileForm();
      await pickPdf();
      await userEvent.click(screen.getByRole("button", { name: tr.knowledge.pdf.next }));
      await waitFor(() => expect(signal?.aborted).toBe(false));
      workspaceHolder.current = { id: "w2", name: "Acme", type: "company", role: "member" };
      rerender(<KnowledgeView />);
      expect(signal?.aborted).toBe(true);
    });

    it("is not offered where the server does not read PDF, nor in a company workspace", async () => {
      const { calls } = bff({ pdfEnabled: false });
      const { unmount } = await openFileForm();
      await waitFor(() =>
        expect(calledWith(vi.mocked(fetch), "GET", "/api/attachments/status?workspace=w1")).toBe(true),
      );
      expect(fileInput().accept).not.toContain("pdf");
      unmount();

      workspaceHolder.current = { id: "w2", name: "Acme", type: "company", role: "owner" };
      vi.mocked(fetch).mockClear();
      await openFileForm();
      expect(fileInput().accept).not.toContain("pdf");
      expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes("attachments"))).toBe(false);
      expect(calls).toEqual([]);
    });

    it("leaves a text file on the old path", async () => {
      const sent: FormData[] = [];
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: string, init?: RequestInit) => {
          if (input.startsWith("/api/attachments/status")) {
            return jsonResponse({ pdf_enabled: true, limits: {} });
          }
          if (init?.method === "POST" && input === "/api/knowledge/documents/file-upload") {
            sent.push(init.body as FormData);
            return jsonResponse(document({ id: "n", title: "Not", source_type: "file_upload" }), 201);
          }
          return jsonResponse([]);
        }),
      );
      await openFileForm();
      await userEvent.type(screen.getByLabelText("Başlık"), "Not");
      await userEvent.upload(fileInput(), new File(["a"], "a.txt", { type: "text/plain" }));
      expect(screen.getByLabelText("Gizlilik")).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Belge oluştur" }));
      expect(await screen.findByText("Not")).toBeInTheDocument();
      expect(sent.map((form) => form.get("sensitivity"))).toEqual(["normal"]);
    });
  });

  it("maps a field-keyed validation error to Turkish, never the English field text", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          return jsonResponse({ content: ["content must not be empty."], code: "invalid" }, 400);
        }
        return jsonResponse([]);
      }),
    );

    render(<KnowledgeView />);
    await screen.findByText("Bu filtrelere uyan belge yok.");

    await userEvent.click(screen.getByRole("button", { name: "Yeni belge" }));
    await userEvent.type(screen.getByLabelText("Başlık"), "Empty doc");
    await userEvent.type(screen.getByLabelText("İçerik"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Belge oluştur" }));

    // A generic validation code keeps the form's own Turkish context; the
    // English field message never renders.
    expect(await screen.findByText("Belge oluşturulamadı.")).toBeInTheDocument();
    expect(screen.queryByText("content must not be empty.")).not.toBeInTheDocument();
  });

  it("moves a document to the trash only after confirmation", async () => {
    const ready = document();
    const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
      if (init?.method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      return jsonResponse([ready]);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<KnowledgeView />);
    await screen.findByText("Lantern mode");
    await userEvent.click(screen.getByRole("button", { name: "Sil" }));
    const dialog = await findConfirmDialog();
    expect(dialog).toHaveTextContent("“Lantern mode” çöp kutusuna taşınır");
    expect(dialog).toHaveTextContent("30 gün içinde");
    expect(calledWith(fetchMock, "DELETE", `/api/knowledge/documents/${ready.id}`)).toBe(false);
    await confirmInDialog("Çöp kutusuna taşı");

    await waitFor(() => {
      expect(screen.queryByText("Lantern mode")).not.toBeInTheDocument();
    });
  });

  it("filters the list by status", async () => {
    const ready = document({ id: "d1", title: "Ready doc", status: "ready" });
    const failed = document({ id: "d2", title: "Failed doc", status: "failed" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([ready, failed])),
    );

    render(<KnowledgeView />);
    await screen.findByText("Ready doc");

    await userEvent.click(screen.getByLabelText("Durum filtresi"));
    await userEvent.click(await screen.findByRole("option", { name: "Başarısız" }));

    expect(screen.queryByText("Ready doc")).not.toBeInTheDocument();
    expect(screen.getByText("Failed doc")).toBeInTheDocument();
  });

  it("closes an in-progress create draft on a workspace switch instead of letting it cross into the new workspace", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse([])),
    );

    const { rerender } = render(<KnowledgeView />);
    await screen.findByText("Bu filtrelere uyan belge yok.");

    await userEvent.click(screen.getByRole("button", { name: "Yeni belge" }));
    await userEvent.type(screen.getByLabelText("Başlık"), "Workspace A draft");
    expect(screen.getByLabelText("Başlık")).toHaveValue("Workspace A draft");

    workspaceHolder.current = { id: "w2", name: "Acme", type: "company", role: "member" };
    rerender(<KnowledgeView />);

    expect(screen.queryByLabelText("Başlık")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Yeni belge" })).toBeInTheDocument();
  });
});

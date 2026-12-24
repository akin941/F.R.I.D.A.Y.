import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { TrashView } from "@/components/trash/TrashView";
import { calledWith, cancelDialog, confirmInDialog, findConfirmDialog } from "@/test/confirm";
import { renderWithClient } from "@/test/render";
import type { ApiKnowledgeDocument, ApiTask } from "@/types/api";

vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "w1", name: "Alice", type: "personal", role: "owner" },
    trashRetentionDays: 10,
  }),
}));

const TASK_ID = "11111111-1111-1111-1111-111111111111";
const DOC_ID = "22222222-2222-2222-2222-222222222222";

function task(overrides: Partial<ApiTask> = {}): ApiTask {
  return {
    id: TASK_ID,
    workspace: "w1",
    title: "Süt al",
    description: "",
    status: "open",
    priority: "normal",
    due_date: null,
    source: "manual",
    created_by: "u1",
    created_at: "2026-09-01T00:00:00Z",
    updated_at: "2026-09-20T00:00:00Z",
    deleted_at: "2026-09-20T12:00:00Z",
    ...overrides,
  } as ApiTask;
}

function document(overrides: Partial<ApiKnowledgeDocument> = {}): ApiKnowledgeDocument {
  return {
    id: DOC_ID,
    workspace: "w1",
    source_type: "pasted_text",
    title: "Toplantı notu",
    status: "ready",
    sensitivity: "normal",
    mime_type: "text/plain",
    byte_size: 10,
    source_url: "",
    error_message: "",
    created_by: "u1",
    created_at: "2026-09-01T00:00:00Z",
    updated_at: "2026-09-21T00:00:00Z",
    deleted_at: "2026-09-21T00:00:00Z",
    ...overrides,
  } as ApiKnowledgeDocument;
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status });
}

function stub(
  tasks: ApiTask[],
  documents: ApiKnowledgeDocument[],
  extra: (url: string, init?: RequestInit) => Response | undefined = () => undefined,
) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const handled = extra(url, init);
    if (handled) return handled;
    if (url === "/api/tasks/trash?workspace=w1") return jsonResponse(tasks);
    if (url === "/api/knowledge/documents/trash?workspace=w1") return jsonResponse(documents);
    if (url === "/api/flows/trash?workspace=w1") return jsonResponse({ flows: [] });
    if (url === "/api/connectors/credentials?workspace=w1&trashed=1") {
      return jsonResponse({ connectors: [], kinds: [], key_configured: true, results: [] });
    }
    if (url === "/api/connectors/feeds?workspace=w1&trashed=1") return jsonResponse({ results: [] });
    if (url === "/api/intents?trashed=1") {
      return jsonResponse({ intents: [], notices_enabled: true, active: 0, max_active: 20 });
    }
    throw new Error(`Unexpected fetch ${init?.method ?? "GET"} ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("TrashView", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("lists trashed tasks and documents with their purge date and the retention window", async () => {
    stub([task()], [document()]);

    renderWithClient(<TrashView />);

    expect(await screen.findByText("Süt al")).toBeInTheDocument();
    expect(screen.getByText("Toplantı notu")).toBeInTheDocument();
    expect(screen.getByText(/10 gün burada kalır/)).toBeInTheDocument();
    const row = screen.getByTestId(`trash-task-${TASK_ID}`);
    // deleted_at + 10 days.
    expect(within(row).getByText(/Kalıcı silinme: 30 Eyl 2026/)).toBeInTheDocument();
  });

  it("shows an empty state", async () => {
    stub([], []);
    renderWithClient(<TrashView />);
    expect(await screen.findByText("Çöp kutusu boş.")).toBeInTheDocument();
  });

  it("restores a task and a document without confirmation (reversible)", async () => {
    const fetchMock = stub([task()], [document()], (url) => {
      if (url === `/api/tasks/${TASK_ID}/restore`) return jsonResponse(task({ deleted_at: null }));
      if (url === `/api/knowledge/documents/${DOC_ID}/restore`) {
        return jsonResponse(document({ deleted_at: null }));
      }
      return undefined;
    });

    renderWithClient(<TrashView />);
    const taskRow = await screen.findByTestId(`trash-task-${TASK_ID}`);
    await userEvent.click(within(taskRow).getByRole("button", { name: "Geri yükle" }));
    await waitFor(() => expect(screen.queryByText("Süt al")).not.toBeInTheDocument());

    const docRow = screen.getByTestId(`trash-document-${DOC_ID}`);
    await userEvent.click(within(docRow).getByRole("button", { name: "Geri yükle" }));
    await waitFor(() => expect(screen.getByText("Çöp kutusu boş.")).toBeInTheDocument());
    expect(calledWith(fetchMock, "POST", `/api/tasks/${TASK_ID}/restore`)).toBe(true);
    expect(calledWith(fetchMock, "POST", `/api/knowledge/documents/${DOC_ID}/restore`)).toBe(true);
  });

  it("reports a refused restore on its row", async () => {
    stub([], [document()], (url) =>
      url.endsWith("/restore")
        ? jsonResponse({ code: "knowledge.duplicate", detail: "dup" }, 400)
        : undefined,
    );

    renderWithClient(<TrashView />);
    const row = await screen.findByTestId(`trash-document-${DOC_ID}`);
    await userEvent.click(within(row).getByRole("button", { name: "Geri yükle" }));

    expect(await within(row).findByRole("alert")).toHaveTextContent(
      "Aynı içerik bu çalışma alanında zaten var.",
    );
  });

  it("requests a gated purge of the selection only after confirmation, never deleting directly", async () => {
    const fetchMock = stub([task()], [document()], (url, init) =>
      url === "/api/approvals/requests" && init?.method === "POST"
        ? jsonResponse({ id: "pr1", workspace: "w1", tool_name: "purge_trash", status: "pending" }, 201)
        : undefined,
    );

    renderWithClient(<TrashView />);
    await screen.findByText("Süt al");
    const purge = screen.getByRole("button", { name: "Seçilenleri kalıcı olarak sil" });
    expect(purge).toBeDisabled();

    await userEvent.click(screen.getByRole("checkbox", { name: "Seç: Süt al" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Seç: Toplantı notu" }));
    expect(screen.getByText("2 öğe seçildi")).toBeInTheDocument();

    await userEvent.click(purge);
    const dialog = await findConfirmDialog();
    expect(dialog).toHaveTextContent("Seçilen 2 öğe için bir onay isteği oluşturulur");
    expect(within(dialog).getByText("Süt al")).toBeInTheDocument();
    await cancelDialog();
    expect(calledWith(fetchMock, "POST", "/api/approvals/requests")).toBe(false);

    await userEvent.click(purge);
    await confirmInDialog("Onay isteği oluştur");

    expect(await screen.findByRole("link", { name: "Onay isteğini aç" })).toHaveAttribute(
      "href",
      "/approvals/pr1",
    );
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(post?.[1]?.body as string)).toEqual({
      workspace: "w1",
      tool_name: "purge_trash",
      payload: { task_ids: [TASK_ID], document_ids: [DOC_ID] },
    });
    // No DELETE anywhere: the purge itself only runs on an approval decision.
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);
    // The rows stay in the trash until the decision.
    expect(screen.getByText("Süt al")).toBeInTheDocument();
    expect(screen.getByText("0 öğe seçildi")).toBeInTheDocument();
  });

  it("selects and clears everything", async () => {
    stub([task()], [document()]);
    renderWithClient(<TrashView />);
    await screen.findByText("Süt al");
    await userEvent.click(screen.getByRole("button", { name: "Tümünü seç" }));
    expect(screen.getByText("2 öğe seçildi")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Seçimi temizle" }));
    expect(screen.getByText("0 öğe seçildi")).toBeInTheDocument();
  });

  it("shows a load error instead of an empty trash", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ code: "channel_forbidden" }, 403)));
    renderWithClient(<TrashView />);
    expect(await screen.findByText("Çöp kutusu yüklenemedi.")).toBeInTheDocument();
    expect(screen.queryByText("Çöp kutusu boş.")).not.toBeInTheDocument();
  });

  it("lists trashed flows for restore only, never for a purge", async () => {
    const FLOW_ID = "33333333-3333-3333-3333-333333333333";
    const fetchMock = stub([], [], (url, init) => {
      if (url === "/api/flows/trash?workspace=w1") {
        return jsonResponse({
          flows: [{ id: FLOW_ID, name: "Sabah akışı", deleted_at: "2026-09-21T00:00:00Z", updated_at: "2026-09-21T00:00:00Z" }],
        });
      }
      if (url === `/api/flows/${FLOW_ID}/restore` && init?.method === "POST") {
        return jsonResponse({ id: FLOW_ID, enabled: false });
      }
      return undefined;
    });
    renderWithClient(<TrashView />);
    const row = await screen.findByTestId(`trash-flow-${FLOW_ID}`);
    expect(within(row).getByText("Sabah akışı")).toBeInTheDocument();
    expect(within(row).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Seçilenleri kalıcı olarak sil" })).not.toBeInTheDocument();
    await userEvent.click(within(row).getByRole("button", { name: "Geri yükle" }));
    await waitFor(() => expect(screen.queryByTestId(`trash-flow-${FLOW_ID}`)).not.toBeInTheDocument());
    expect(fetchMock).toHaveBeenCalledWith(`/api/flows/${FLOW_ID}/restore`, expect.objectContaining({ method: "POST" }));
  });

  it("lists trashed credentials for restore only", async () => {
    const CRED_ID = "44444444-4444-4444-4444-444444444444";
    const fetchMock = stub([], [], (url, init) => {
      if (url === "/api/connectors/credentials?workspace=w1&trashed=1") {
        return jsonResponse({
          connectors: ["github"],
          kinds: ["bearer"],
          key_configured: true,
          results: [{ id: CRED_ID, connector: "github", name: "token", kind: "bearer", hint: "", created_at: "2026-09-21T00:00:00Z", deleted_at: "2026-09-21T00:00:00Z" }],
        });
      }
      if (url === `/api/connectors/credentials/${CRED_ID}/restore` && init?.method === "POST") {
        return jsonResponse({ id: CRED_ID });
      }
      return undefined;
    });
    renderWithClient(<TrashView />);
    const row = await screen.findByTestId(`trash-credential-${CRED_ID}`);
    expect(within(row).getByText("github.token")).toBeInTheDocument();
    expect(within(row).queryByRole("checkbox")).not.toBeInTheDocument();
    await userEvent.click(within(row).getByRole("button", { name: "Geri yükle" }));
    await waitFor(() => expect(screen.queryByTestId(`trash-credential-${CRED_ID}`)).not.toBeInTheDocument());
    expect(fetchMock).toHaveBeenCalledWith(`/api/connectors/credentials/${CRED_ID}/restore`, expect.objectContaining({ method: "POST" }));
  });

  it("lists trashed standing intents for restore and for the gated purge (Phase 18 D7)", async () => {
    const INTENT_ID = "55555555-5555-4555-8555-555555555555";
    const row = {
      id: INTENT_ID,
      label: "Rapor bitince",
      status: "cancelled",
      created_at: "2026-09-20T00:00:00Z",
      deleted_at: "2026-09-21T00:00:00Z",
    };
    const fetchMock = stub([], [], (url, init) => {
      if (url === "/api/intents?trashed=1") {
        return jsonResponse({ intents: [row], notices_enabled: true, active: 0, max_active: 20 });
      }
      if (url === "/api/approvals/requests" && init?.method === "POST") {
        return jsonResponse({ id: "pr2", workspace: "w1", tool_name: "purge_trash", status: "pending" }, 201);
      }
      if (url === `/api/intents/${INTENT_ID}/restore` && init?.method === "POST") {
        return jsonResponse({ ...row, status: "active", deleted_at: null });
      }
      return undefined;
    });
    renderWithClient(<TrashView />);
    const item = await screen.findByTestId(`trash-intent-${INTENT_ID}`);
    expect(screen.getByText("Haber istekleri (1)")).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("checkbox", { name: "Seç: Rapor bitince" }));
    await userEvent.click(screen.getByRole("button", { name: "Seçilenleri kalıcı olarak sil" }));
    await confirmInDialog("Onay isteği oluştur");
    await screen.findByRole("link", { name: "Onay isteğini aç" });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => url === "/api/approvals/requests" && init?.method === "POST",
    );
    expect(JSON.parse(post?.[1]?.body as string).payload).toEqual({
      task_ids: [],
      document_ids: [],
      intent_ids: [INTENT_ID],
    });
    await userEvent.click(within(item).getByRole("button", { name: "Geri yükle" }));
    await waitFor(() =>
      expect(screen.queryByTestId(`trash-intent-${INTENT_ID}`)).not.toBeInTheDocument(),
    );
    expect(calledWith(fetchMock, "POST", `/api/intents/${INTENT_ID}/restore`)).toBe(true);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);
  });

  it("lists trashed chat attachments for restore and for the gated purge (Phase 22 D15)", async () => {
    const ATTACHMENT_ID = "66666666-6666-4666-8666-666666666666";
    const row = {
      id: ATTACHMENT_ID,
      kind: "document",
      label: "<b>mektup</b>.txt",
      created_at: "2026-09-20T00:00:00Z",
      deleted_at: "2026-09-21T00:00:00Z",
    };
    const fetchMock = stub([], [], (url, init) => {
      if (url === "/api/attachments/trash?workspace=w1&page=1") {
        return jsonResponse({ attachments: [row], page: 1, has_next: false });
      }
      if (url === "/api/approvals/requests" && init?.method === "POST") {
        return jsonResponse({ id: "pr3", workspace: "w1", tool_name: "purge_trash", status: "pending" }, 201);
      }
      if (url === `/api/attachments/${ATTACHMENT_ID}/restore?workspace=w1` && init?.method === "POST") {
        return jsonResponse({ ...row, deleted_at: null });
      }
      return undefined;
    });
    renderWithClient(<TrashView />);
    const item = await screen.findByTestId(`trash-attachment-${ATTACHMENT_ID}`);
    expect(item).toHaveTextContent("<b>mektup</b>.txt");
    expect(screen.getByText("Sohbet ekleri (1)")).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("checkbox", { name: "Seç: <b>mektup</b>.txt" }));
    await userEvent.click(screen.getByRole("button", { name: "Seçilenleri kalıcı olarak sil" }));
    await confirmInDialog("Onay isteği oluştur");
    await screen.findByRole("link", { name: "Onay isteğini aç" });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => url === "/api/approvals/requests" && init?.method === "POST",
    );
    expect(JSON.parse(post?.[1]?.body as string).payload).toEqual({
      task_ids: [],
      document_ids: [],
      attachment_ids: [ATTACHMENT_ID],
    });
    await userEvent.click(within(item).getByRole("button", { name: "Geri yükle" }));
    await waitFor(() =>
      expect(screen.queryByTestId(`trash-attachment-${ATTACHMENT_ID}`)).not.toBeInTheDocument(),
    );
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);
  });

  it("a refused credentials list never hides the other rows", async () => {
    stub([task()], [], (url) =>
      url === "/api/connectors/credentials?workspace=w1&trashed=1"
        ? jsonResponse({ detail: "no", code: "connector.permission_denied" }, 403)
        : undefined,
    );
    renderWithClient(<TrashView />);
    expect(await screen.findByText("Süt al")).toBeInTheDocument();
    expect(screen.queryByText("Kimlik bilgileri")).not.toBeInTheDocument();
  });
});

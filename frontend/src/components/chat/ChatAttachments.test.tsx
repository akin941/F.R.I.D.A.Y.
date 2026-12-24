import { readFileSync } from "node:fs";
import path from "node:path";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, createEvent, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ChatView } from "@/components/chat/ChatView";
import { attachmentNotices } from "@/components/chat/AttachmentTray";
import type { ComposerAttachment } from "@/components/chat/useComposerAttachments";
import { tr } from "@/lib/i18n/tr";
import { cancelDialog, confirmInDialog, findConfirmDialog } from "@/test/confirm";
import { renderWithClient } from "@/test/render";
import type {
  ApiAttachment,
  ApiAttachmentStatus,
  ApiConversation,
  ApiMessage,
  ApiMessageAttachment,
} from "@/types/api";

/** Phase 22 branch 3 (brief D15): files in the chat, against a mocked BFF. */

const copy = tr.chat.attachments;
const ADD_BUTTON = /^Dosya ekle/;

const { holder } = vi.hoisted(() => ({
  holder: { type: "personal" as "personal" | "company" },
}));
vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "w1", name: "Alice", type: holder.type, role: "owner" },
    user: { id: "u1" },
    trashRetentionDays: 12,
  }),
}));

const uuid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const frame = (payload: unknown) => `data: ${JSON.stringify(payload)}\n\n`;

function conversation(overrides: Partial<ApiConversation> = {}): ApiConversation {
  return {
    id: "c1",
    workspace: "w1",
    title: "Sohbet bir",
    created_by: null,
    created_at: "2026-12-01T00:00:00Z",
    private: false,
    personal_data: false,
    origin_channel: "web",
    ...overrides,
  };
}

function msg(overrides: Partial<ApiMessage> & Pick<ApiMessage, "id">): ApiMessage {
  return {
    conversation: "c1",
    role: "user",
    content: "",
    status: "complete",
    model_usage: null,
    created_by: "u1",
    created_at: "t",
    memories_used: [],
    chunks_used: [],
    overlay_source_workspaces: {},
    intent: "chat",
    intent_payload: {},
    channel: "web",
    confirmed_task: null,
    chunk_documents: {},
    ...overrides,
  };
}

function sent(overrides: Partial<ApiMessageAttachment> = {}): ApiMessageAttachment {
  return {
    id: uuid(900),
    kind: "image",
    label: "eski.png",
    width: 10,
    height: 10,
    page_count: null,
    truncated: false,
    cloud_allowed: false,
    available: true,
    ...overrides,
  };
}

function status(overrides: Partial<ApiAttachmentStatus> = {}): ApiAttachmentStatus {
  return {
    limits: {
      image_max_bytes: 4_194_304,
      text_max_bytes: 1_000_000,
      text_max_chars: 200_000,
      per_message: 4,
      images_per_message: 2,
      pdf_max_bytes: 10_485_760,
      pdf_max_pages: 100,
      per_day: 100,
      today: 0,
      unattached_hours: 24,
      retention_days: 90,
      trash_retention_days: 30,
    },
    storage: { used_bytes: 0, max_bytes: 268_435_456 },
    pdf_enabled: true,
    vision: { local: true, cloud: true },
    chat_local: true,
    chat_cloud: true,
    ...overrides,
  };
}

interface SentBody {
  content: string;
  attachments?: { id: string; cloud_allowed: boolean }[];
  acknowledge_private?: boolean;
}

/** A BFF with a store: what the tests drive and look at. */
function bff(
  options: {
    conversations?: ApiConversation[];
    messages?: Record<string, ApiMessage[]>;
    status?: () => Response;
    live?: (page: number) => Response;
    upload?: (file: File, signal?: AbortSignal | null) => Response | Promise<Response> | undefined;
    remove?: () => Response | Promise<Response>;
    send?: (body: SentBody, url: string, init: RequestInit) => Response | undefined;
  } = {},
) {
  const state = {
    uploads: [] as File[],
    sends: [] as { url: string; body: SentBody }[],
    deletes: [] as string[],
    saves: [] as { url: string; body: unknown }[],
    created: 0,
    statusUrls: [] as string[],
    livePages: [] as number[],
    conversations: options.conversations ?? [conversation()],
    messages: options.messages ?? {},
  };
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (url.startsWith("/api/conversations?")) return json(state.conversations);
    if (url === "/api/conversations" && method === "POST") {
      state.created += 1;
      const created = conversation({ id: `new${state.created}`, title: `Yeni ${state.created}` });
      state.conversations = [created, ...state.conversations];
      return json(created, 201);
    }
    if (url.startsWith("/api/attachments/status")) {
      state.statusUrls.push(url);
      return options.status?.() ?? json(status());
    }
    if (url.startsWith("/api/attachments?") && method === "GET") {
      const page = Number(new URL(url, "http://x").searchParams.get("page"));
      state.livePages.push(page);
      return options.live?.(page) ?? json({ attachments: state.uploads.map((_, i) => ({ id: uuid(i + 1) })), page, has_next: false });
    }
    if (url.startsWith("/api/attachments?") && method === "POST") {
      const file = (init!.body as FormData).get("file") as File;
      state.uploads.push(file);
      const answer = await options.upload?.(file, init!.signal);
      if (answer) return answer;
      const row: Partial<ApiAttachment> = {
        id: uuid(state.uploads.length),
        kind: file.type.startsWith("image/") ? "image" : "document",
        label: file.name,
        size: file.size,
        width: null,
        height: null,
        page_count: null,
        truncated: false,
      };
      return json(row, 201);
    }
    if (url.includes("/to-knowledge?") && method === "POST") {
      state.saves.push({ url, body: JSON.parse(init!.body as string) });
      return json({ document_id: uuid(700) }, 201);
    }
    if (url.startsWith("/api/attachments/") && method === "DELETE") {
      state.deletes.push(url);
      return options.remove?.() ?? new Response(null, { status: 204 });
    }
    const found = /^\/api\/conversations\/(\w+)\/messages$/.exec(url);
    if (found && method === "GET") return json(state.messages[found[1]!] ?? []);
    if (found && method === "POST") {
      const body = JSON.parse(init!.body as string) as SentBody;
      state.sends.push({ url, body });
      return options.send?.(body, url, init!) ?? reply();
    }
    throw new Error(`unexpected fetch ${method} ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return state;
}

function reply(extra: Record<string, unknown> = {}) {
  return new Response(
    frame({ type: "status", state: "waiting_model" }) +
      frame({ type: "chunk", text: "Bir kedi." }) +
      frame({ type: "done", message_id: "a1", ...extra }),
    { status: 200 },
  );
}

/** A reply the test feeds; aborting the request breaks it like a real one. */
function liveReply(init: RequestInit) {
  const encoder = new TextEncoder();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  init.signal?.addEventListener("abort", () =>
    controller.error(new DOMException("aborted", "AbortError")),
  );
  return {
    response: new Response(stream, { status: 200 }),
    push: (payload: unknown) => controller.enqueue(encoder.encode(frame(payload))),
    close: () => controller.close(),
  };
}

const ackRequired = (overrides: Record<string, unknown> = {}) =>
  json(
    {
      code: "attachment_private_ack_required",
      already_private: false,
      memories_to_archive: 2,
      suggestions_to_reject: 1,
      personal_data_effect: "limited",
      ...overrides,
    },
    409,
  );

const png = (name = "kedi.png") => new File(["png"], name, { type: "image/png" });
const text = (name = "not.txt", content = "metin") => new File([content], name, { type: "text/plain" });

const composer = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Mesaj" });
const sendButton = () => screen.getByRole("button", { name: "Gönder" });
const chips = () => screen.queryAllByTestId("attachment-chip");
const cloudSwitch = (name: string) => screen.getByRole("switch", { name: copy.cloudFor(name) });
const notices = () => screen.getByTestId("attachment-notices");

async function open(title = "Sohbet bir") {
  const result = renderWithClient(<ChatView />);
  await userEvent.click(
    await within(screen.getByTestId("conversation-column")).findByRole("button", { name: title }),
  );
  await waitFor(() => expect(composer()).toBeEnabled());
  return result;
}

async function pick(...files: File[]) {
  await screen.findByRole("button", { name: ADD_BUTTON });
  // `applyAccept` would hide what a drop or a lax file dialog lets through.
  await userEvent.upload(screen.getByTestId("attachment-input"), files, { applyAccept: false });
}

async function ready(count: number) {
  await waitFor(() => {
    expect(chips()).toHaveLength(count);
    for (const chip of chips()) expect(chip).toHaveAttribute("data-state", "ready");
  });
}

async function ask(question = "Bu ne?") {
  await userEvent.type(composer(), question);
  await userEvent.click(sendButton());
}

beforeEach(() => {
  holder.type = "personal";
  window.localStorage.clear();
  vi.stubGlobal(
    "createImageBitmap",
    vi.fn(async () => ({ width: 20, height: 10, close: () => undefined })),
  );
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    fillStyle: "",
    fillRect: () => undefined,
    drawImage: () => undefined,
  } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((callback, type) =>
    callback(new Blob(["drawn"], { type })),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("where files can be added", () => {
  it("offers the button in a personal workspace only", async () => {
    const state = bff();
    const { unmount } = await open();
    expect(await screen.findByRole("button", { name: ADD_BUTTON })).toBeEnabled();
    expect(screen.getByLabelText(copy.input)).toHaveAttribute("type", "file");
    unmount();

    holder.type = "company";
    const asked = state.statusUrls.length;
    await open();
    expect(screen.queryByRole("button", { name: ADD_BUTTON })).not.toBeInTheDocument();
    expect(state.statusUrls).toHaveLength(asked);
  });

  it.each([
    [404, "attachments_disabled"],
    [403, "permission_denied"],
  ])("hides it on a %i %s", async (code, name) => {
    const state = bff({ status: () => json({ code: name }, code) });
    await open();
    await waitFor(() => expect(state.statusUrls.length).toBeGreaterThan(0));
    expect(screen.queryByRole("button", { name: ADD_BUTTON })).not.toBeInTheDocument();
  });

  it.each([400, 408, 429, 500])("keeps it when the status read failed with %i", async (code) => {
    bff({ status: () => json({}, code) });
    await open();
    await pick(text());
    await ready(1);
  });

  it("a message without files is sent exactly as before", async () => {
    const state = bff();
    await open();
    await ask("Merhaba");
    await waitFor(() => expect(state.sends).toHaveLength(1));
    expect(Object.keys(state.sends[0]!.body)).toEqual(["content", "client_local_date"]);
  });
});

describe("adding files", () => {
  it("uploads a picked picture and a document at once, and shows a chip each", async () => {
    const state = bff();
    await open();
    await pick(png(), new File(["# Başlık"], "plan.md", { type: "" }));
    await ready(2);
    expect(state.uploads.map((file) => [file.name, file.type])).toEqual([
      ["kedi.png", "image/png"],
      ["plan.md", "text/markdown"],
    ]);
    const list = screen.getByRole("list", { name: copy.list });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(chips()[0]).toHaveTextContent("kedi.png");
    expect(chips()[0]).toHaveTextContent("Hazır");
    // The preview is the stored picture from the BFF.
    expect(chips()[0]!.querySelector("img")).toHaveAttribute(
      "src",
      `/api/attachments/${uuid(1)}/image?workspace=w1`,
    );
    expect(chips()[1]!.querySelector("img")).toBeNull();
    expect(screen.getByTestId("attachment-tray")).toHaveTextContent(copy.retention(24, 90));
    // Nothing was asked of a model.
    expect(state.sends).toHaveLength(0);
  });

  it("takes a drop on the chat column and lets other drags pass", async () => {
    const state = bff();
    await open();
    await screen.findByRole("button", { name: ADD_BUTTON });
    const column = screen.getByTestId("chat-column");
    const files = { types: ["Files"], files: [text()] };
    expect(fireEvent.dragOver(column, { dataTransfer: files })).toBe(false);
    expect(screen.getByText(copy.dropHere)).toBeInTheDocument();
    expect(fireEvent.drop(column, { dataTransfer: files })).toBe(false);
    expect(screen.queryByText(copy.dropHere)).not.toBeInTheDocument();
    await ready(1);
    expect(fireEvent.dragOver(column, { dataTransfer: { types: ["text/plain"], files: [] } })).toBe(
      true,
    );
    expect(screen.queryByText(copy.dropHere)).not.toBeInTheDocument();
    expect(state.uploads).toHaveLength(1);
  });

  function paste(files: File[], plain: string) {
    const event = createEvent.paste(composer(), {
      clipboardData: { files, getData: (type: string) => (type === "text/plain" ? plain : "") },
    });
    fireEvent(composer(), event);
    return event.defaultPrevented;
  }

  it("takes a pasted picture or file; a text paste stays a text paste", async () => {
    const state = bff();
    await open();
    await screen.findByRole("button", { name: ADD_BUTTON });
    expect(paste([], "yalnız metin")).toBe(false);
    // Copied from a document: the text with a picture of itself.
    expect(paste([png("image.png")], "yalnız metin")).toBe(false);
    expect(chips()).toHaveLength(0);
    expect(paste([png("image.png")], "")).toBe(true);
    // Copied in a file manager: the file, and its name as text.
    expect(paste([text("not.txt")], "not.txt")).toBe(true);
    await ready(2);
    expect(chips().map((chip) => chip.querySelector("[title]")!.textContent)).toEqual([
      "image.png",
      "not.txt",
    ]);
    expect(state.uploads).toHaveLength(2);
  });

  it.each([
    ["false", () => json(status({ pdf_enabled: false }))],
    ["unknown", () => json({}, 500)],
  ])("does not offer PDF while pdf_enabled is %s, and refuses a dropped one", async (_name, answer) => {
    const state = bff({ status: answer });
    await open();
    expect(await screen.findByRole("button", { name: copy.addLabel(false) })).toBeInTheDocument();
    expect(screen.getByTestId("attachment-input").getAttribute("accept")).not.toMatch(/pdf/i);
    await pick(new File(["%PDF"], "fatura.pdf", { type: "application/pdf" }), text());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("“fatura.pdf”: Bu dosya türü eklenemiyor");
    await ready(1);
    expect(state.uploads.map((file) => file.name)).toEqual(["not.txt"]);
  });

  it("offers PDF when pdf_enabled, and shows its pages and the cut", async () => {
    const state = bff({
      upload: (file) =>
        json(
          { id: uuid(1), kind: "document", label: file.name, size: 4, page_count: 12, truncated: true },
          201,
        ),
    });
    await open();
    expect(await screen.findByRole("button", { name: copy.addLabel(true) })).toBeInTheDocument();
    expect(screen.getByTestId("attachment-input").getAttribute("accept")).toContain(
      ".pdf,application/pdf",
    );
    await pick(new File(["%PDF"], "Fatura.PDF", { type: "" }), new File(["x"], "a.docx"));
    await ready(1);
    expect(state.uploads.map((file) => [file.name, file.type])).toEqual([
      ["Fatura.PDF", "application/pdf"],
    ]);
    expect(chips()[0]).toHaveTextContent("12 sayfa");
    expect(chips()[0]).toHaveTextContent(copy.storedTruncated);
    expect(screen.getByRole("alert")).toHaveTextContent(copy.unsupportedWithPdf);
    await ask();
    const bubble = await screen.findByTestId("message-attachment");
    expect(bubble).toHaveTextContent("12 sayfa");
    expect(bubble).toHaveTextContent(copy.storedTruncated);
  });

  it("keeps to the server's limits per message", async () => {
    const state = bff();
    await open();
    // Let the limits arrive first.
    await waitFor(() => expect(state.statusUrls.length).toBeGreaterThan(0));
    await pick(png("1.png"), png("2.png"), png("3.png"));
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.tooManyImages(2));
    await ready(2);
    await pick(text("3.txt"), text("4.txt"), text("5.txt"));
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.tooMany(4));
    await ready(4);
    expect(state.uploads).toHaveLength(4);
  });

  it("a hostile file name is literal text", async () => {
    bff({ messages: { c1: [msg({ id: "u1", content: "x", attachments: [sent({ kind: "document", label: "<img src=x onerror=alert(1)>.txt" })] })] } });
    await open();
    await pick(text("<img src=x onerror=alert(2)>.txt"));
    await ready(1);
    expect(chips()[0]).toHaveTextContent("<img src=x onerror=alert(2)>.txt");
    expect(screen.getByTestId("message-attachment")).toHaveTextContent("<img src=x onerror=alert(1)>.txt");
    expect(document.querySelector("img[src='x']")).toBeNull();
  });
});

describe("upload states", () => {
  it("blocks sending until the upload ends, and announces both", async () => {
    let finish!: (response: Response | undefined) => void;
    const state = bff({
      upload: () => new Promise<Response>((resolve) => (finish = resolve as typeof finish)),
    });
    await open();
    await pick(text());
    await waitFor(() => expect(state.uploads).toHaveLength(1));
    expect(chips()[0]).toHaveTextContent(copy.uploading);
    expect(screen.getByTestId("attachment-live")).toHaveTextContent("not.txt yükleniyor");
    expect(screen.getByTestId("attachment-tray")).toHaveTextContent(copy.waitForUploads);
    await userEvent.type(composer(), "Bu ne?{Enter}");
    expect(sendButton()).toBeDisabled();
    expect(state.sends).toHaveLength(0);

    await act(async () => finish(json({ id: uuid(1), kind: "document", label: "not.txt", size: 5, truncated: true }, 201)));
    await ready(1);
    expect(screen.getByTestId("attachment-live")).toHaveTextContent("not.txt eklendi");
    expect(chips()[0]).toHaveTextContent(copy.storedTruncated);
    expect(sendButton()).toBeEnabled();
  });

  it.each([
    [400, { code: "attachment_invalid", reason: "not_utf8" }, copy.invalidReasons.not_utf8, false],
    [400, { code: "attachment_invalid", reason: "empty" }, copy.invalidReasons.empty, false],
    [400, { code: "attachment_invalid", reason: "nul" }, copy.invalidReasons.nul, false],
    [400, { code: "attachment_invalid", reason: "encrypted" }, "Bu PDF şifreli", false],
    [400, { code: "attachment_invalid", reason: "too_many_pages" }, "sayfa sayısı sınırın üstünde", false],
    [400, { code: "attachment_invalid", reason: "no_text" }, "okunabilir metin yok", false],
    [400, { code: "attachment_invalid", reason: "unreadable" }, "Bu PDF okunamadı", false],
    [400, { code: "attachment_invalid", reason: "too_complex" }, "süre ya da bellek sınırı", false],
    [400, { code: "attachment_invalid", reason: "novel" }, "Bu dosya okunamadı", false],
    [413, { code: "attachment_too_large" }, "Dosya çok büyük", false],
    [415, { code: "attachment_unsupported_type" }, "Bu dosya türü eklenemiyor", false],
    [429, { code: "attachment_daily_cap" }, "Bugünkü dosya ekleme sınırına ulaşıldı", true],
    [409, { code: "attachment_storage_full" }, "Ekler için ayrılan alan dolu", true],
    [409, { code: "attachment_busy" }, "Şu anda başka bir PDF okunuyor", true],
    [403, { code: "attachment_personal_only" }, "Dosya yalnızca kişisel alanında eklenebilir", true],
    [404, { code: "attachments_disabled" }, "Sohbet ekleri kapalı", true],
    [500, {}, copy.uploadFailed, true],
  ])("a refused upload (%i %j) says why and blocks sending", async (code, body, reason, retryable) => {
    bff({ upload: () => json(body, code) });
    await open();
    await pick(text());
    await waitFor(() => expect(chips()[0]).toHaveAttribute("data-state", "failed"));
    expect(chips()[0]).toHaveTextContent(copy.failed);
    expect(chips()[0]).toHaveTextContent(reason!);
    expect(screen.getByTestId("attachment-live")).toHaveTextContent(reason!);
    expect(screen.queryByRole("button", { name: copy.retryUpload("not.txt") }) !== null).toBe(retryable);
    await userEvent.type(composer(), "Bu ne?");
    expect(sendButton()).toBeDisabled();
    expect(screen.getByTestId("attachment-tray")).toHaveTextContent(copy.fixFailed);
  });

  it("uploads again on request after the connection failed", async () => {
    let fail = true;
    const state = bff({
      upload: () => {
        if (fail) throw new TypeError("Failed to fetch");
        return undefined;
      },
    });
    await open();
    await pick(text());
    await waitFor(() => expect(chips()[0]).toHaveTextContent(copy.uploadFailed));
    fail = false;
    await userEvent.click(screen.getByRole("button", { name: copy.retryUpload("not.txt") }));
    await ready(1);
    expect(state.uploads).toHaveLength(2);
  });

  it("a picture the browser cannot open is not uploaded", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn().mockRejectedValue(new DOMException("no")));
    const state = bff();
    await open();
    await pick(new File(["x"], "IMG.HEIC", { type: "image/heic" }));
    await waitFor(() => expect(chips()[0]).toHaveTextContent(copy.undecodable));
    expect(state.uploads).toHaveLength(0);
  });
});

describe("removing", () => {
  it("moves focus to the next chip, then the one before, then the button; unused files are trashed", async () => {
    const state = bff();
    await open();
    await pick(text("1.txt"), text("2.txt"), text("3.txt"));
    await ready(3);
    const button = (name: string) => screen.getByRole("button", { name: copy.remove(name) });
    button("2.txt").focus();
    await userEvent.keyboard("{Enter}");
    expect(button("3.txt")).toHaveFocus();
    expect(screen.getByTestId("attachment-live")).toHaveTextContent("2.txt kaldırıldı");
    await userEvent.keyboard("{Enter}");
    expect(button("1.txt")).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: ADD_BUTTON })).toHaveFocus();
    expect(state.deletes).toEqual(
      [2, 3, 1].map((n) => `/api/attachments/${uuid(n)}?workspace=w1`),
    );
  });

  it("cancels an upload that is still running", async () => {
    let signal: AbortSignal | null | undefined;
    bff({
      upload: (_file, s) => {
        signal = s;
        return new Promise<Response>((_resolve, reject) =>
          s!.addEventListener("abort", () => reject(new DOMException("x", "AbortError"))),
        );
      },
    });
    await open();
    await pick(text());
    await waitFor(() => expect(signal).toBeDefined());
    await userEvent.click(screen.getByRole("button", { name: copy.remove("not.txt") }));
    expect(signal!.aborted).toBe(true);
    expect(chips()).toHaveLength(0);
  });

  it("stops uploading when the page is left, files still waiting included", async () => {
    let signal: AbortSignal | null | undefined;
    const state = bff({
      upload: (_file, s) => {
        signal = s;
        return new Promise<Response>((_resolve, reject) =>
          s!.addEventListener("abort", () => reject(new DOMException("x", "AbortError"))),
        );
      },
    });
    const { unmount } = await open();
    await pick(text("1.txt"), text("2.txt"));
    await waitFor(() => expect(signal).toBeDefined());
    unmount();
    expect(signal!.aborted).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(state.uploads).toHaveLength(1);
  });
});

describe("consent and notices", () => {
  it("consent is off, belongs to one file, and the notice follows it", async () => {
    bff();
    await open();
    expect(notices()).toBeEmptyDOMElement();
    await pick(text("1.txt"), text("2.txt"));
    await ready(2);
    expect(cloudSwitch("1.txt")).not.toBeChecked();
    expect(cloudSwitch("2.txt")).not.toBeChecked();
    expect(notices()).toHaveTextContent(copy.privacyNotice);
    await userEvent.click(cloudSwitch("1.txt"));
    expect(cloudSwitch("2.txt")).not.toBeChecked();
    expect(notices()).toHaveTextContent(copy.privacyNotice);
    expect(notices()).toHaveTextContent(copy.mixedConsent);
    await userEvent.click(cloudSwitch("2.txt"));
    expect(notices()).toBeEmptyDOMElement();
    await userEvent.click(cloudSwitch("2.txt"));
    await userEvent.click(screen.getByRole("button", { name: copy.remove("2.txt") }));
    expect(notices()).toBeEmptyDOMElement();
  });

  it("says nothing about privacy in a conversation that is already personal", async () => {
    const state = bff({ conversations: [conversation({ personal_data: true })] });
    await open();
    await pick(text());
    await ready(1);
    expect(notices()).toBeEmptyDOMElement();
    expect(state.statusUrls.at(-1)).toBe("/api/attachments/status?workspace=w1&personal_data=true");
  });

  it("disables the switch, with the reason, when no cloud model could read the file", async () => {
    bff({ status: () => json(status({ chat_cloud: false, chat_local: false })) });
    await open();
    await pick(text());
    await ready(1);
    await waitFor(() => expect(cloudSwitch("not.txt")).toBeDisabled());
    expect(cloudSwitch("not.txt")).toHaveAccessibleDescription(copy.cloudUnavailable);
    expect(notices()).toHaveTextContent(copy.models.documentNone);
  });

  it("does not carry consent into another conversation", async () => {
    bff({ conversations: [conversation(), conversation({ id: "c2", title: "Sohbet iki" })] });
    await open();
    await pick(text());
    await ready(1);
    await userEvent.click(cloudSwitch("not.txt"));
    await userEvent.click(
      within(screen.getByTestId("conversation-column")).getByRole("button", { name: "Sohbet iki" }),
    );
    await waitFor(() => expect(cloudSwitch("not.txt")).not.toBeChecked());
  });

  const item = (kind: "image" | "document", cloudAllowed = false) =>
    ({ kind, cloudAllowed, state: "ready" }) as ComposerAttachment;
  const models = (local: boolean, cloud: boolean) => ({
    vision: { local, cloud },
    chat_local: local,
    chat_cloud: cloud,
  });

  it.each([
    ["local picture", [item("image")], models(true, false), null],
    ["picture, only cloud", [item("image")], models(false, true), copy.models.imageNeedsConsent],
    ["picture allowed, only cloud", [item("image", true)], models(false, true), null],
    ["picture, nothing", [item("image")], models(false, false), copy.models.imageNone],
    ["document, only cloud", [item("document")], models(false, true), copy.models.documentNeedsConsent],
    ["document allowed, nothing", [item("document", true)], models(false, false), copy.models.documentNone],
    [
      "one of two allowed, only cloud",
      [item("image", true), item("document")],
      models(false, true),
      copy.models.imageNeedsConsent,
    ],
    ["unknown models", [item("image")], null, null],
    ["no files", [], models(false, false), null],
  ])("model notice: %s", (_name, items, available, expected) => {
    expect(attachmentNotices(items, available, false).model).toBe(expected);
  });

  it.each([
    ["no local model", models(false, true), tr.chat.streamErrors.conversation_local_only],
    ["a local model", models(true, true), null],
    ["unknown models", null, null],
  ])("a local-only conversation never suggests consent: %s", (_name, available, model) => {
    for (const allowed of [false, true]) {
      expect(attachmentNotices([item("document", allowed), item("image")], available, true, true)).toEqual({
        privacy: null,
        mixed: null,
        model,
        cloudUsable: false,
        cloudReason: copy.cloudLocalOnly,
      });
    }
  });

  it("tells before sending that a local-only conversation needs a new one", async () => {
    bff({
      conversations: [conversation({ personal_data: true, local_only: true })],
      status: () => json(status({ chat_local: false })),
    });
    await open();
    await pick(text());
    await ready(1);
    await waitFor(() => expect(notices()).toHaveTextContent("Yeni bir sohbet başlat."));
    expect(notices()).not.toHaveTextContent(copy.models.documentNeedsConsent);
    expect(cloudSwitch("not.txt")).toBeDisabled();
    expect(cloudSwitch("not.txt")).toHaveAccessibleDescription(copy.cloudLocalOnly);
  });

  it("a document next to a picture needs a model that sees", () => {
    const split = { vision: { local: false, cloud: false }, chat_local: true, chat_cloud: true };
    expect(attachmentNotices([item("document")], split, false)).toMatchObject({ model: null, cloudUsable: true });
    expect(attachmentNotices([item("document"), item("image")], split, false)).toMatchObject({
      model: copy.models.imageNone,
      cloudUsable: false,
    });
  });
});

describe("sending", () => {
  it("sends ids and consent only, empties the composer and starts the next message without consent", async () => {
    const state = bff();
    await open();
    await pick(png(), text());
    await ready(2);
    await userEvent.click(cloudSwitch("kedi.png"));
    await ask();
    await waitFor(() => expect(state.sends).toHaveLength(1));
    const { body } = state.sends[0]!;
    expect(body.content).toBe("Bu ne?");
    expect(body.attachments).toEqual([
      { id: uuid(1), cloud_allowed: true },
      { id: uuid(2), cloud_allowed: false },
    ]);
    expect(body).not.toHaveProperty("acknowledge_private");
    expect(chips()).toHaveLength(0);
    expect(composer()).toHaveValue("");
    // The optimistic bubble shows them, with the consent.
    const list = await screen.findByTestId("message-attachments");
    expect(list).toHaveTextContent("kedi.png");
    expect(list).toHaveTextContent(copy.cloudAllowed);

    await waitFor(() => expect(sendButton()).toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: copy.againFor("kedi.png") }));
    expect(cloudSwitch("kedi.png")).not.toBeChecked();
    await ask("Peki bu?");
    await waitFor(() => expect(state.sends).toHaveLength(2));
    expect(state.sends[1]!.body.attachments).toEqual([{ id: uuid(1), cloud_allowed: false }]);
    expect(state.uploads).toHaveLength(2);
  });

  it("refreshes them after a personal connector read as well", async () => {
    const state = bff({
      send: () => {
        state.conversations = [conversation({ private: true, personal_data: true })];
        return reply({ connector_reads: [{ source: "google_mail", data_class: "personal" }] });
      },
    });
    await open();
    await ask("Postamda ne var?");
    expect(await screen.findByTestId("personal-data-notice")).toBeInTheDocument();
  });

  it("still needs a question", async () => {
    const state = bff();
    await open();
    await pick(text());
    await ready(1);
    expect(sendButton()).toBeDisabled();
    expect(state.sends).toHaveLength(0);
  });

  it("refreshes the conversation's privacy flags after a local turn", async () => {
    const state = bff({
      send: () => {
        state.conversations = [conversation({ private: true, personal_data: true })];
        return undefined;
      },
    });
    await open();
    await pick(text());
    await ready(1);
    await ask();
    expect(await screen.findByTestId("personal-data-notice")).toBeInTheDocument();
  });

  it.each([
    [400, { code: "attachment_not_supported_here" }, copy.commandsNotSupported],
    [400, { code: "attachment_too_many" }, "Bu mesajda çok fazla ek var"],
    [404, { code: "attachment_not_found" }, "Bu ek bulunamadı"],
    [404, { code: "attachments_disabled" }, "Sohbet ekleri kapalı"],
    [409, { code: "attachment_vision_required", cloud_consent_helps: true }, copy.models.imageNeedsConsent],
    [409, { code: "attachment_model_cooling" }, "Model art arda hata verdi"],
    [409, { code: "no_provider" }, copy.models.documentNone],
    [500, {}, tr.chat.sendFailed],
  ])("a refusal (%i %j) puts text, files and consent back", async (code, body, message) => {
    const state = bff({ send: () => json(body, code) });
    await open();
    await pick(text("1.txt"), text("2.txt"));
    await ready(2);
    await userEvent.click(cloudSwitch("2.txt"));
    await ask();
    expect(await screen.findByText(message, { exact: false })).toBeInTheDocument();
    expect(composer()).toHaveValue("Bu ne?");
    await ready(2);
    expect(cloudSwitch("1.txt")).not.toBeChecked();
    expect(cloudSwitch("2.txt")).toBeChecked();
    expect(screen.queryByTestId("user-message")).not.toBeInTheDocument();
    // A missing file is not a missing conversation.
    expect(screen.queryByText(tr.chat.unavailable)).not.toBeInTheDocument();
    expect(state.uploads).toHaveLength(2);
    expect(state.deletes).toHaveLength(0);
  });

  describe("a file that is gone", () => {
    const row = (n: number) => ({ id: uuid(n) });

    it("is marked alone; the others stay, and it can be removed or uploaded again", async () => {
      let refuse = true;
      const state = bff({
        send: () => (refuse ? json({ code: "attachment_not_found" }, 404) : undefined),
        // The second page holds the one that is still there.
        live: (page) =>
          json({ attachments: page === 1 ? [row(50)] : [row(2)], page, has_next: page === 1 }),
      });
      await open();
      await pick(text("1.txt"), text("2.txt"), text("3.txt"));
      await ready(3);
      await ask();
      await waitFor(() =>
        expect(chips().map((chip) => chip.getAttribute("data-state"))).toEqual([
          "gone",
          "ready",
          "gone",
        ]),
      );
      expect(state.livePages).toEqual([1, 2]);
      expect(chips()[0]).toHaveTextContent(copy.gone);
      expect(chips()[0]).toHaveTextContent(copy.goneHint);
      expect(screen.getByTestId("attachment-live")).toHaveTextContent("1.txt, 3.txt");
      expect(screen.getByTestId("attachment-tray")).toHaveTextContent(copy.fixGone);
      expect(sendButton()).toBeDisabled();
      expect(screen.queryByRole("switch", { name: copy.cloudFor("1.txt") })).not.toBeInTheDocument();

      // Nothing is left to trash.
      await userEvent.click(screen.getByRole("button", { name: copy.remove("1.txt") }));
      expect(screen.getByRole("button", { name: copy.remove("2.txt") })).toHaveFocus();
      expect(state.deletes).toHaveLength(0);
      await userEvent.click(screen.getByRole("button", { name: copy.retryUpload("3.txt") }));
      await ready(2);
      refuse = false;
      await userEvent.click(sendButton());
      await waitFor(() => expect(state.sends).toHaveLength(2));
      expect(state.sends[1]!.body.attachments!.map(({ id }) => id)).toEqual([uuid(2), uuid(4)]);
    });

    it("from an old message has no upload again, and its thumbnail goes", async () => {
      bff({
        messages: { c1: [msg({ id: "u1", content: "x", attachments: [sent()] })] },
        send: () => json({ code: "attachment_not_found" }, 404),
        live: () => json({ attachments: [], page: 1, has_next: false }),
      });
      await open();
      await userEvent.click(await screen.findByRole("button", { name: copy.againFor("eski.png") }));
      await ask();
      await waitFor(() => expect(chips()[0]).toHaveAttribute("data-state", "gone"));
      expect(chips()[0]!.querySelector("img")).toBeNull();
      expect(
        screen.queryByRole("button", { name: copy.retryUpload("eski.png") }),
      ).not.toBeInTheDocument();
    });

    it("nothing is marked when the list cannot be read", async () => {
      const state = bff({
        send: () => json({ code: "attachment_not_found" }, 404),
        live: () => json({}, 404),
      });
      await open();
      await pick(text());
      await ready(1);
      await ask();
      await waitFor(() => expect(state.livePages).toEqual([1]));
      expect(await screen.findByText("Bu ek bulunamadı", { exact: false })).toBeInTheDocument();
      await ready(1);
    });
  });

  it("after a server error 'Kaldır' trashes nothing: the message may be stored with the file", async () => {
    const state = bff({ send: () => json({}, 502) });
    await open();
    await pick(text());
    await ready(1);
    await ask();
    await ready(1);
    await userEvent.click(screen.getByRole("button", { name: copy.remove("not.txt") }));
    expect(chips()).toHaveLength(0);
    expect(state.deletes).toHaveLength(0);
  });

  it("after a refusal that stored nothing 'Kaldır' still trashes an unused file", async () => {
    const state = bff({ send: () => json({ code: "attachment_vision_required" }, 409) });
    await open();
    await pick(text());
    await ready(1);
    await ask();
    await ready(1);
    await userEvent.click(screen.getByRole("button", { name: copy.remove("not.txt") }));
    expect(state.deletes).toHaveLength(1);
  });

  it("a double click, or Enter twice, sends once", async () => {
    const state = bff();
    await open();
    await pick(text());
    await ready(1);
    await userEvent.type(composer(), "Bu ne?");
    await userEvent.dblClick(sendButton());
    await waitFor(() => expect(screen.getByText("Bir kedi.")).toBeInTheDocument());
    expect(state.sends).toHaveLength(1);

    await pick(text("2.txt"));
    await ready(1);
    await userEvent.type(composer(), "Ya bu?");
    // Both before React can render again.
    const enter = () =>
      composer().dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      );
    act(() => {
      enter();
      enter();
    });
    await waitFor(() => expect(sendButton()).toBeInTheDocument());
    expect(state.sends).toHaveLength(2);
  });

  it("a conversation that is gone is still said to be gone", async () => {
    bff({ send: () => json({ code: "not_found" }, 404) });
    await open();
    await pick(text());
    await ready(1);
    await ask();
    expect(await screen.findByText(tr.chat.unavailable)).toBeInTheDocument();
  });
});

describe("the privacy question", () => {
  /** The server: a local file needs the owner's answer, once per message. */
  const strict = (effects: Record<string, unknown> = {}) => (body: SentBody) =>
    body.acknowledge_private ? undefined : ackRequired(effects);

  async function reachDialog(effects: Record<string, unknown> = {}) {
    const state = bff({ send: strict(effects) });
    await open();
    await pick(text());
    await ready(1);
    await ask();
    return { state, dialog: await screen.findByRole("alertdialog") };
  }

  it("names what changes, with focus on the choice that changes nothing here", async () => {
    const { dialog, state } = await reachDialog();
    expect(dialog).toHaveAccessibleName("Bu sohbet kalıcı olarak özel olacak");
    expect(dialog).toHaveTextContent("Bu işlem geri alınamaz.");
    expect(dialog).toHaveTextContent(
      "Bu sohbetten öğrenilen 2 hafıza kaydı arşivlenecek, bekleyen 1 öneri reddedilecek. Bu sohbetten artık yeni hafıza çıkarılmayacak.",
    );
    expect(dialog).toHaveTextContent(copy.dialog.limited);
    expect(dialog).not.toHaveTextContent(copy.dialog.unavailable);
    await waitFor(() =>
      expect(within(dialog).getByRole("button", { name: "Yeni sohbette sor" })).toHaveFocus(),
    );
    const results = await axe.run(dialog, { rules: { "color-contrast": { enabled: false } } });
    expect(results.violations).toEqual([]);
    expect(state.sends).toHaveLength(1);
  });

  it.each([
    [{ already_private: true, memories_to_archive: 0, suggestions_to_reject: 0 }, "Bu sohbette model seçimi kısıtlanacak", /hafıza/, null],
    [{ memories_to_archive: 0, suggestions_to_reject: 0 }, "Bu sohbet kalıcı olarak özel olacak", /arşivlenecek|reddedilecek|\b0\b/, "yeni hafıza çıkarılmayacak"],
    [{ memories_to_archive: 0 }, "Bu sohbet kalıcı olarak özel olacak", /arşivlenecek/, "bekleyen 1 öneri reddedilecek"],
    [{ personal_data_effect: "unavailable" }, "Bu sohbet kalıcı olarak özel olacak", null, copy.dialog.unavailable],
    [{ personal_data_effect: "limited" }, "Bu sohbet kalıcı olarak özel olacak", /Şu anda böyle bir model yok/, copy.dialog.limited],
  ])("variant %j", async (effects, title, absent, present) => {
    const { dialog } = await reachDialog(effects);
    expect(dialog).toHaveAccessibleName(title);
    if (absent) expect(dialog.textContent).not.toMatch(absent);
    if (present) expect(dialog).toHaveTextContent(present);
  });

  it("'Vazgeç' and Escape send nothing and leave the message in the box", async () => {
    const { state, dialog } = await reachDialog();
    await userEvent.click(within(dialog).getByRole("button", { name: "Vazgeç" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    await waitFor(() => expect(composer()).toHaveFocus());
    expect(composer()).toHaveValue("Bu ne?");
    await ready(1);

    // Asked again: the earlier question gave no answer.
    await userEvent.click(sendButton());
    await screen.findByRole("alertdialog");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(state.sends).toHaveLength(2);
    expect(state.sends.every(({ body }) => !body.acknowledge_private)).toBe(true);
  });

  it("'Devam et' sends the same message once, and the next message asks again", async () => {
    const { state, dialog } = await reachDialog();
    await userEvent.click(within(dialog).getByRole("button", { name: "Devam et" }));
    await waitFor(() => expect(state.sends).toHaveLength(2));
    expect(state.sends[1]!.body).toEqual({ ...state.sends[0]!.body, acknowledge_private: true });
    expect(state.uploads).toHaveLength(1);
    expect(chips()).toHaveLength(0);
    expect(composer()).toHaveValue("");
    expect(screen.getAllByTestId("user-message")).toHaveLength(1);

    await waitFor(() => expect(sendButton()).toBeInTheDocument());
    await pick(text("2.txt"));
    await ready(1);
    await ask("Bir daha");
    await screen.findByRole("alertdialog");
    expect(state.sends).toHaveLength(3);
    expect(state.sends[2]!.body).not.toHaveProperty("acknowledge_private");
  });

  it("'Yeni sohbette sor' moves the message to a new conversation and answers there", async () => {
    const { state } = await reachDialog();
    // Keyboard only: focus is already on it.
    await waitFor(() => expect(screen.getByRole("button", { name: "Yeni sohbette sor" })).toHaveFocus());
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(state.sends).toHaveLength(2));
    expect(state.created).toBe(1);
    expect(state.sends[1]).toEqual({
      url: "/api/conversations/new1/messages",
      body: { ...state.sends[0]!.body, acknowledge_private: true },
    });
    expect(state.uploads).toHaveLength(1);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(composer()).toHaveValue("");
    expect(chips()).toHaveLength(0);
    expect(await screen.findByTestId("message-attachments")).toHaveTextContent("not.txt");
  });

  it.each(["Devam et", "Yeni sohbette sor"])("'%s' clicked twice sends once", async (name) => {
    const { state } = await reachDialog();
    const button = screen.getByRole("button", { name });
    act(() => {
      button.click();
      button.click();
    });
    await waitFor(() => expect(state.sends).toHaveLength(2));
    await waitFor(() => expect(sendButton()).toBeInTheDocument());
    expect(state.sends).toHaveLength(2);
    expect(state.created).toBe(name === "Devam et" ? 0 : 1);
    expect(state.uploads).toHaveLength(1);
  });

  it("Enter twice on 'Yeni sohbette sor' creates one conversation", async () => {
    const { state } = await reachDialog();
    await waitFor(() => expect(screen.getByRole("button", { name: "Yeni sohbette sor" })).toHaveFocus());
    await userEvent.keyboard("{Enter}{Enter}");
    await waitFor(() => expect(state.sends).toHaveLength(2));
    await waitFor(() => expect(sendButton()).toBeInTheDocument());
    expect(state.created).toBe(1);
    expect(state.sends).toHaveLength(2);
  });

  it("keeps the message when the new conversation cannot be created", async () => {
    const { state } = await reachDialog();
    const answer = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      url === "/api/conversations" ? json({}, 500) : answer(url, init),
    );
    await userEvent.click(screen.getByRole("button", { name: "Yeni sohbette sor" }));
    expect(await screen.findByText(tr.chat.newChatFailed)).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(composer()).toHaveValue("Bu ne?");
    await ready(1);
    expect(state.sends).toHaveLength(1);
  });
});

describe("waiting and the reply", () => {
  it("shows and announces the wait, a long one differently, until the answer comes", async () => {
    let live!: ReturnType<typeof liveReply>;
    bff({
      send: (_body, _url, init) => {
        live = liveReply(init);
        return live.response;
      },
    });
    await open();
    await pick(png());
    await ready(1);
    await ask();
    await waitFor(() => expect(live).toBeDefined());
    const wait = { type: "status", state: "waiting_model" };
    act(() => live.push(wait));
    expect(await screen.findByTestId("waiting-note")).toHaveTextContent("Görsel inceleniyor…");
    expect(screen.getByTestId("chat-live")).toHaveTextContent("Görsel inceleniyor…");
    expect(screen.getByTestId("waiting-note")).not.toHaveTextContent(copy.waiting.long);
    act(() => {
      live.push(wait);
      live.push(wait);
    });
    await waitFor(() =>
      expect(screen.getByTestId("waiting-note")).toHaveTextContent(copy.waiting.long),
    );
    expect(screen.getByTestId("chat-live")).toHaveTextContent(copy.waiting.long);
    act(() => live.push({ type: "chunk", text: "Bir kedi." }));
    expect(await screen.findByText("Bir kedi.")).toBeInTheDocument();
    expect(screen.queryByTestId("waiting-note")).not.toBeInTheDocument();
    act(() => {
      live.push({ type: "done", message_id: "a1", attachments_truncated: true });
      live.close();
    });
    expect(await screen.findByTestId("reply-truncated")).toHaveTextContent(copy.replyTruncated);
  });

  it("keeps the cut-document notice on the stored reply", async () => {
    const state = bff({
      send: () => {
        state.messages.c1 = [
          msg({ id: "u1", content: "Bu ne?", attachments: [sent({ kind: "document", label: "not.txt" })] }),
          msg({ id: "a1", role: "assistant", content: "Bir kedi." }),
        ];
        return reply({ attachments_truncated: true });
      },
    });
    await open();
    await pick(text());
    await ready(1);
    await ask();
    await waitFor(() => expect(screen.getAllByTestId("message-attachment")).toHaveLength(1));
    expect(await screen.findByTestId("reply-truncated")).toBeInTheDocument();
    expect(screen.getAllByTestId("assistant-message")).toHaveLength(1);
  });

  it.each([
    ["timeout", copy.timeout],
    ["budget_exceeded", copy.budget],
    ["attachment_vision_required", "Bu görsele bakabilecek bir model yok."],
  ])("an error after the message was stored (%s) has its own text", async (type, message) => {
    const state = bff({
      send: () => new Response(frame({ type: "error", error_type: type }), { status: 200 }),
    });
    await open();
    await pick(png());
    await ready(1);
    await ask();
    expect(await screen.findByText(message)).toBeInTheDocument();
    // Stored: nothing goes back into the composer; "Tekrar dene" repeats it.
    expect(chips()).toHaveLength(0);
    await userEvent.click(await screen.findByRole("button", { name: "Tekrar dene" }));
    await waitFor(() => expect(state.sends).toHaveLength(2));
    expect(state.sends[1]!.body).toEqual(state.sends[0]!.body);
    expect(state.uploads).toHaveLength(1);
  });

  describe("a dropped stream", () => {
    const question = msg({ id: "u1", content: "Bu ne?", attachments: [sent({ id: uuid(1) })] });

    /** Sends a picture, then breaks the stream (or presses "Durdur"). */
    async function drop(how: "broken" | "stopped") {
      let live!: ReturnType<typeof liveReply>;
      const state = bff({
        send: (_body, _url, init) => {
          live = liveReply(init);
          return live.response;
        },
      });
      await open();
      await pick(png());
      await ready(1);
      await userEvent.type(composer(), "Bu ne?");
      vi.useFakeTimers();
      await act(async () => fireEvent.click(sendButton()));
      await act(async () => live.push({ type: "status", state: "waiting_model" }));
      return {
        state,
        end: () =>
          act(async () => {
            if (how === "broken") live.close();
            else fireEvent.click(screen.getByRole("button", { name: "Durdur" }));
          }),
      };
    }
    const pass = (seconds: number) => act(() => vi.advanceTimersByTimeAsync(seconds * 1000));
    const retry = () => screen.queryByRole("button", { name: "Tekrar dene" });

    it.each(["broken", "stopped"] as const)(
      "(%s) offers no retry while the first call may run, and shows its late reply",
      async (how) => {
        const { state, end } = await drop(how);
        state.messages.c1 = [question];
        await end();
        await pass(170);
        expect(retry()).not.toBeInTheDocument();
        expect(screen.getByTestId("assistant-message")).toHaveTextContent(copy.stillRunning);
        expect(screen.getByTestId("chat-live")).toHaveTextContent(copy.stillRunning);
        state.messages.c1 = [question, msg({ id: "a1", role: "assistant", content: "Bir kedi." })];
        await pass(16);
        expect(screen.getByText("Bir kedi.")).toBeInTheDocument();
        expect(screen.getAllByTestId("assistant-message")).toHaveLength(1);
        expect(screen.queryByText(copy.stillRunning)).not.toBeInTheDocument();
        expect(retry()).not.toBeInTheDocument();
        expect(state.sends).toHaveLength(1);
      },
    );

    it("offers the retry once the server stored a failed reply", async () => {
      const { state, end } = await drop("broken");
      state.messages.c1 = [question];
      await end();
      await pass(5);
      expect(retry()).not.toBeInTheDocument();
      state.messages.c1 = [question, msg({ id: "a1", role: "assistant", status: "failed" })];
      await pass(16);
      expect(retry()).toBeInTheDocument();
    });

    it("offers it after the longest model timeout when no reply was stored", async () => {
      const { state, end } = await drop("broken");
      state.messages.c1 = [question];
      await end();
      await pass(590);
      expect(retry()).not.toBeInTheDocument();
      await pass(40);
      expect(retry()).toBeInTheDocument();
      expect(screen.queryByText(copy.stillRunning)).not.toBeInTheDocument();
    });

    it("offers it soon when the question never arrived", async () => {
      const { end } = await drop("broken");
      await end();
      await pass(5);
      expect(retry()).not.toBeInTheDocument();
      await pass(16);
      expect(retry()).toBeInTheDocument();
    });
  });

  it("'Tekrar dene' repeats an old message's files and consent, and says so", async () => {
    const files = [sent({ cloud_allowed: true }), sent({ id: uuid(901), kind: "document", label: "b.txt" })];
    const state = bff({
      messages: {
        c1: [
          msg({ id: "u1", content: "Bu ne?", attachments: files }),
          msg({ id: "a1", role: "assistant", status: "failed" }),
        ],
      },
    });
    await open();
    expect(await screen.findByText(copy.retryRepeats(1, 2))).toBeInTheDocument();
    await userEvent.type(composer(), "yarım kalan");
    await userEvent.click(screen.getByRole("button", { name: "Tekrar dene" }));
    await waitFor(() => expect(state.sends).toHaveLength(1));
    expect(state.sends[0]!.body).toMatchObject({
      content: "Bu ne?",
      attachments: [
        { id: uuid(900), cloud_allowed: true },
        { id: uuid(901), cloud_allowed: false },
      ],
    });
    // The message being written is not touched.
    expect(composer()).toHaveValue("yarım kalan");
  });

  it("offers no retry when a file is gone", async () => {
    bff({
      messages: {
        c1: [
          msg({ id: "u1", content: "Bu ne?", attachments: [sent({ available: false })] }),
          msg({ id: "a1", role: "assistant", status: "failed" }),
        ],
      },
    });
    await open();
    expect(await screen.findByText(copy.retryUnavailable)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Tekrar dene" })).not.toBeInTheDocument();
  });
});

describe("files of sent messages", () => {
  const history = (attachments: ApiMessageAttachment[]) => ({
    messages: { c1: [msg({ id: "u1", content: "Bu ne?", attachments })] },
  });

  it("shows pictures, documents, trashed and purged files apart, in words", async () => {
    bff(
      history([
        sent({ cloud_allowed: true }),
        sent({ id: uuid(901), kind: "document", label: "uzun.pdf", page_count: 7, truncated: true }),
        sent({ id: uuid(902), label: "çöpte.png", available: false }),
        sent({ id: null, label: "", kind: "document", available: false }),
      ]),
    );
    await open();
    const [picture, documentChip, trashed, purged] = await screen.findAllByTestId("message-attachment");
    const image = within(picture!).getByRole("img", { name: copy.imageAlt("eski.png") });
    expect(image).toHaveAttribute("src", `/api/attachments/${uuid(900)}/image?workspace=w1`);
    expect(picture).toHaveTextContent(copy.cloudAllowed);
    expect(documentChip).toHaveTextContent(copy.storedTruncated);
    expect(documentChip).toHaveTextContent("7 sayfa");
    expect(picture).not.toHaveTextContent("sayfa");
    expect(documentChip).not.toHaveTextContent(copy.cloudAllowed);
    expect(trashed).toHaveTextContent("çöpte.png");
    expect(trashed).toHaveTextContent(copy.inTrash);
    expect(within(trashed!).getByRole("link", { name: copy.openTrash })).toHaveAttribute("href", "/trash");
    expect(purged).toHaveTextContent(copy.deleted);
    expect(purged!.querySelector("a")).toBeNull();
    for (const gone of [trashed!, purged!]) {
      expect(gone.querySelector("img")).toBeNull();
      expect(within(gone).queryByRole("button")).not.toBeInTheDocument();
    }
    // A picture that does not load leaves its name, not a broken image.
    fireEvent.error(image);
    expect(within(picture!).queryByRole("img")).not.toBeInTheDocument();
    expect(picture).toHaveTextContent("eski.png");
  });

  it("'Tekrar ekle' adds it once, with consent off, and moves to the text box; removing it trashes nothing", async () => {
    const state = bff(history([sent({ cloud_allowed: true })]));
    await open();
    const again = await screen.findByRole("button", { name: copy.againFor("eski.png") });
    await userEvent.click(again);
    expect(chips()).toHaveLength(1);
    expect(cloudSwitch("eski.png")).not.toBeChecked();
    expect(composer()).toHaveFocus();
    await userEvent.click(again);
    expect(screen.getByRole("alert")).toHaveTextContent(copy.alreadyAdded);
    expect(chips()).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: copy.remove("eski.png") }));
    expect(chips()).toHaveLength(0);
    expect(state.uploads).toHaveLength(0);
    expect(state.deletes).toHaveLength(0);
  });
});

describe("a sent document into the knowledge base", () => {
  const save = tr.knowledge.save;

  it("is offered for live documents only, and saves privately by default", async () => {
    const state = bff({
      messages: {
        c1: [
          msg({
            id: "u1",
            content: "Bu ne?",
            attachments: [
              sent(),
              sent({ id: uuid(901), kind: "document", label: "sözleşme.pdf", truncated: true }),
              sent({ id: uuid(902), kind: "document", label: "çöpte.txt", available: false }),
              sent({ id: null, kind: "document", label: "", available: false }),
            ],
          }),
        ],
      },
    });
    await open();
    const buttons = await screen.findAllByRole("button", { name: /^Bilgi tabanına ekle/ });
    expect(buttons.map((button) => button.getAttribute("aria-label"))).toEqual([
      copy.toKnowledgeFor("sözleşme.pdf"),
    ]);
    await userEvent.click(buttons[0]!);
    const dialog = screen.getByRole("dialog", { name: save.title });
    expect(dialog).toHaveTextContent("“sözleşme.pdf”");
    expect(dialog).toHaveTextContent(save.truncated);
    await userEvent.click(within(dialog).getByRole("button", { name: save.submit }));
    expect(await within(dialog).findByText(new RegExp(save.saved))).toBeInTheDocument();
    expect(state.saves).toEqual([
      {
        url: `/api/attachments/${uuid(901)}/to-knowledge?workspace=w1`,
        body: { title: "sözleşme.pdf", sensitivity: "private", confirm_cloud: false },
      },
    ]);
    await userEvent.click(within(dialog).getAllByRole("button", { name: save.close })[0]!);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(buttons[0]).toHaveFocus());
    expect(state.deletes).toEqual([]);
    expect(state.sends).toEqual([]);
  });

  it("is not offered while attachments are turned off", async () => {
    bff({
      status: () => json({ code: "attachments_disabled" }, 404),
      messages: { c1: [msg({ id: "u1", attachments: [sent({ kind: "document", label: "a.txt" })] })] },
    });
    await open();
    expect(await screen.findByTestId("message-attachment")).toHaveTextContent("a.txt");
    expect(screen.queryByRole("button", { name: /Bilgi tabanına ekle/ })).not.toBeInTheDocument();
  });
});

describe("deleting a sent file", () => {
  const CONFIRM = tr.confirm.trash.confirm;
  const NOTE = { id: uuid(901), kind: "document" as const, label: "not.txt" };
  const URL_NOTE = `/api/attachments/${uuid(901)}?workspace=w1`;
  const deleteButton = (name: string) => screen.findByRole("button", { name: copy.deleteFor(name) });
  const live = () => screen.getByTestId("attachment-live");
  const closed = () =>
    waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());

  /** The same note in two messages, next to a picture. */
  const twice = (note: Partial<ApiMessageAttachment> = {}) => [
    msg({ id: "u1", content: "Bu ne?", attachments: [sent(), sent({ ...NOTE, ...note })] }),
    msg({ id: "a1", role: "assistant", content: "Bir not." }),
    msg({ id: "u2", content: "Ya bu?", attachments: [sent({ ...NOTE, ...note })] }),
  ];

  /** A store in which the note is no longer live once it was deleted. */
  function store(after: Partial<ApiMessageAttachment> = { available: false }, remove?: () => Response) {
    const messages = { c1: twice() };
    return bff({
      messages,
      remove: () => {
        messages.c1 = twice(after);
        return remove?.() ?? new Response(null, { status: 204 });
      },
    });
  }

  it("is offered for live files only", async () => {
    bff({
      messages: {
        c1: [
          msg({
            id: "u1",
            attachments: [
              sent(),
              sent(NOTE),
              sent({ id: uuid(902), label: "çöpte.png", available: false }),
              sent({ id: null, label: "", available: false }),
            ],
          }),
        ],
      },
    });
    await open();
    await deleteButton("eski.png");
    expect(
      screen.getAllByRole("button", { name: /^Sil/ }).map((b) => b.getAttribute("aria-label")),
    ).toEqual([copy.deleteFor("eski.png"), copy.deleteFor("not.txt")]);
  });

  it("is not offered while attachments are turned off", async () => {
    bff({
      status: () => json({ code: "attachments_disabled" }, 404),
      messages: { c1: twice() },
    });
    await open();
    await screen.findAllByTestId("message-attachment");
    expect(screen.queryByRole("button", { name: /^Sil/ })).not.toBeInTheDocument();
  });

  it("says what happens first; cancelling changes nothing and returns the focus", async () => {
    const state = bff({ messages: { c1: twice() } });
    await open();
    await userEvent.click(await deleteButton("eski.png"));
    let dialog = await findConfirmDialog();
    expect(dialog).toHaveAccessibleName(copy.deleteTitle);
    expect(dialog).toHaveAccessibleDescription(copy.deleteDescription("eski.png", 12));
    expect(dialog).toHaveTextContent("12 gün");
    expect(dialog).toHaveTextContent("bütün mesajlardan");
    await cancelDialog();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: copy.deleteFor("eski.png") })).toHaveFocus(),
    );

    // Only a document can have a copy in the knowledge base.
    const [note] = await screen.findAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(note!);
    dialog = await findConfirmDialog();
    expect(dialog).toHaveAccessibleDescription(
      `${copy.deleteDescription("not.txt", 12)} ${copy.deleteKeepsKnowledge}`,
    );
    await userEvent.keyboard("{Escape}");
    await closed();
    await waitFor(() => expect(note).toHaveFocus());
    expect(state.deletes).toEqual([]);
    expect(live()).toBeEmptyDOMElement();
  });

  it("marks the file in every message, announces it and focuses its card", async () => {
    const state = store();
    await open();
    const cards = await screen.findAllByTestId("message-attachment");
    await userEvent.click(within(cards[1]!).getByRole("button", { name: copy.deleteFor("not.txt") }));
    await confirmInDialog(CONFIRM);
    await closed();
    expect(state.deletes).toEqual([URL_NOTE]);
    for (const card of [cards[1]!, cards[2]!]) {
      await waitFor(() => expect(card).toHaveTextContent(copy.inTrash));
      expect(within(card).getByRole("link", { name: copy.openTrash })).toBeInTheDocument();
      expect(within(card).queryByRole("button")).not.toBeInTheDocument();
    }
    expect(within(cards[0]!).getByRole("button", { name: copy.deleteFor("eski.png") })).toBeEnabled();
    await waitFor(() => expect(cards[1]).toHaveFocus());
    expect(live()).toHaveTextContent(copy.live.trashed("not.txt"));
    expect(live()).toHaveAttribute("role", "status");
  });

  it("announces only when the page is no longer hidden behind the dialog", async () => {
    store();
    await open();
    const [button] = await screen.findAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(button!);
    await findConfirmDialog();
    expect(live().closest("[aria-hidden=true]")).not.toBeNull();
    const hiddenWhenSet: boolean[] = [];
    const observer = new MutationObserver(() =>
      hiddenWhenSet.push(live().closest("[aria-hidden=true]") !== null),
    );
    observer.observe(live(), { childList: true, characterData: true, subtree: true });
    await confirmInDialog(CONFIRM);
    await waitFor(() => expect(live()).toHaveTextContent(copy.live.trashed("not.txt")));
    await waitFor(() => expect(hiddenWhenSet.length).toBeGreaterThan(0));
    expect(hiddenWhenSet).not.toContain(true);
    observer.disconnect();
  });

  it("marks it in the other conversations already read, before they are read again", async () => {
    const messages = { c1: twice(), c2: twice() };
    const state = bff({
      conversations: [conversation(), conversation({ id: "c2", title: "Sohbet iki" })],
      messages,
    });
    const { client } = await open("Sohbet iki");
    await screen.findAllByTestId("message-attachment");
    const column = within(screen.getByTestId("conversation-column"));
    await userEvent.click(column.getByRole("button", { name: "Sohbet bir" }));
    const [button] = await screen.findAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(button!);
    await confirmInDialog(CONFIRM);
    await closed();
    expect(state.deletes).toEqual([URL_NOTE]);
    const other = ["w1", "conversations", "c2", "messages"];
    const note = client.getQueryData<ApiMessage[]>(other)![0]!.attachments![1]!;
    expect([note.id, note.available]).toEqual([NOTE.id, false]);
    expect(client.getQueryState(other)!.isInvalidated).toBe(true);
  });

  it("leaves the banner of a dropped connection alone", async () => {
    const messages = { c1: twice() };
    bff({
      messages,
      send: () => new Response(frame({ type: "chunk", text: "Yarım" }), { status: 200 }),
      remove: () => {
        messages.c1 = twice({ available: false });
        return new Response(null, { status: 204 });
      },
    });
    await open();
    await ask();
    expect(await screen.findByText(tr.chat.disconnected)).toBeInTheDocument();
    const [button] = screen.getAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(button!);
    await confirmInDialog(CONFIRM);
    await closed();
    await waitFor(() => expect(screen.getAllByText(copy.openTrash)).toHaveLength(2));
    expect(screen.getByText(tr.chat.disconnected)).toBeInTheDocument();
  });

  it("a message refused after the deletion does not bring the file back as ready", async () => {
    let refuse!: (response: Response) => void;
    bff({
      messages: { c1: twice() },
      send: () => new Promise<Response>((resolve) => (refuse = resolve)) as never,
    });
    await open();
    const [again] = await screen.findAllByRole("button", { name: copy.againFor("not.txt") });
    await userEvent.click(again!);
    await ask();
    const [button] = screen.getAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(button!);
    await confirmInDialog(CONFIRM);
    await closed();
    expect(chips()).toHaveLength(0);
    await act(async () => refuse(json({}, 429)));
    await waitFor(() => expect(chips()).toHaveLength(1));
    expect(chips()[0]).toHaveAttribute("data-state", "gone");
    expect(sendButton()).toBeDisabled();
  });

  it("shows the trashed state even when the history cannot be read again", async () => {
    const state = bff({ messages: { c1: twice() } });
    await open();
    const [button] = await screen.findAllByRole("button", { name: copy.deleteFor("not.txt") });
    // The mocked read fails from here on.
    Object.defineProperty(state.messages, "c1", {
      get: () => {
        throw new Error("down");
      },
    });
    await userEvent.click(button!);
    await confirmInDialog(CONFIRM);
    await waitFor(() => expect(screen.getAllByText(copy.openTrash)).toHaveLength(2));
  });

  it.each([
    ["a server error", () => json({}, 500), copy.deleteFailed],
    ["a refusal", () => json({ code: "attachments_disabled" }, 404), null],
    ["no connection", () => Promise.reject(new TypeError("offline")), tr.errors.generic],
  ])("keeps everything after %s, and can be tried again", async (_name, remove, message) => {
    let broken = true;
    const state = bff({
      messages: { c1: twice() },
      remove: () => (broken ? remove() : new Response(null, { status: 204 })),
    });
    await open();
    const [button] = await screen.findAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(button!);
    await confirmInDialog(CONFIRM);
    const alert = await within(await findConfirmDialog()).findByRole("alert");
    if (message) expect(alert).toHaveTextContent(message);
    expect(alert).not.toBeEmptyDOMElement();
    expect(live()).toBeEmptyDOMElement();
    expect(screen.queryByText(copy.openTrash)).not.toBeInTheDocument();
    broken = false;
    await confirmInDialog(CONFIRM);
    await closed();
    expect(state.deletes).toHaveLength(2);
  });

  it("keeps the file and returns the focus when the owner gives up after an error", async () => {
    bff({ messages: { c1: twice() }, remove: () => json({}, 500) });
    await open();
    const [button] = await screen.findAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(button!);
    await confirmInDialog(CONFIRM);
    await within(await findConfirmDialog()).findByRole("alert");
    await cancelDialog();
    await waitFor(() => expect(button).toHaveFocus());
    expect(screen.queryByText(copy.openTrash)).not.toBeInTheDocument();
  });

  it.each([
    ["trashed", { available: false }, copy.inTrash],
    ["purged", { id: null, label: "", available: false }, copy.deleted],
  ])("a file already %s in another tab is not an error", async (_name, after, shown) => {
    store(after, () => json({ code: "attachment_not_found" }, 404));
    await open();
    const cards = await screen.findAllByTestId("message-attachment");
    await userEvent.click(within(cards[2]!).getByRole("button", { name: copy.deleteFor("not.txt") }));
    await confirmInDialog(CONFIRM);
    await closed();
    await waitFor(() => expect(cards[2]).toHaveTextContent(shown));
    expect(cards[1]).toHaveTextContent(shown);
    await waitFor(() => expect(cards[2]).toHaveFocus());
    expect(live()).toHaveTextContent(copy.live.alreadyTrashed("not.txt"));
  });

  it("the same file waiting in the composer is marked and blocks sending", async () => {
    const state = store();
    await open();
    const [again] = await screen.findAllByRole("button", { name: copy.againFor("not.txt") });
    await userEvent.click(again!);
    await pick(text("yeni.txt"));
    await ready(2);
    await userEvent.type(composer(), "Bir daha bak");
    expect(sendButton()).toBeEnabled();

    const [button] = screen.getAllByRole("button", { name: copy.deleteFor("not.txt") });
    await userEvent.click(button!);
    await confirmInDialog(CONFIRM);
    await closed();
    expect(chips().map((chip) => chip.getAttribute("data-state"))).toEqual(["gone", "ready"]);
    await waitFor(() => expect(live()).toHaveTextContent(copy.live.trashedWaiting));
    expect(sendButton()).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: copy.remove("not.txt") }));
    expect(composer()).toHaveValue("Bir daha bak");
    await userEvent.click(sendButton());
    await waitFor(() => expect(state.sends).toHaveLength(1));
    expect(state.sends[0]!.body.attachments).toEqual([{ id: uuid(1), cloud_allowed: false }]);
    expect(state.deletes).toEqual([URL_NOTE]);
  });

  it("a failed reply can no longer be repeated with the deleted file", async () => {
    const rows = (note: Partial<ApiMessageAttachment> = {}) => [
      msg({ id: "u1", content: "Bu ne?", attachments: [sent({ ...NOTE, ...note })] }),
      msg({ id: "a1", role: "assistant", status: "failed" }),
    ];
    const messages = { c1: rows() };
    bff({
      messages,
      remove: () => {
        messages.c1 = rows({ available: false });
        return new Response(null, { status: 204 });
      },
    });
    await open();
    expect(await screen.findByRole("button", { name: "Tekrar dene" })).toBeInTheDocument();
    await userEvent.click(await deleteButton("not.txt"));
    await confirmInDialog(CONFIRM);
    expect(await screen.findByText(copy.retryUnavailable)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Tekrar dene" })).not.toBeInTheDocument();
  });

  it("is not offered on a message that is still being sent, but marks the file there too", async () => {
    let stream!: ReturnType<typeof liveReply>;
    const messages: Record<string, ApiMessage[]> = {
      c1: [msg({ id: "u1", content: "Bu ne?", attachments: [sent(NOTE)] })],
    };
    bff({
      messages,
      send: (_body, _url, init) => {
        stream = liveReply(init);
        return stream.response;
      },
      remove: () => {
        messages.c1 = [
          msg({ id: "u1", content: "Bu ne?", attachments: [sent({ ...NOTE, available: false })] }),
        ];
        return new Response(null, { status: 204 });
      },
    });
    await open();
    await userEvent.click(await screen.findByRole("button", { name: copy.againFor("not.txt") }));
    await ask("Ya şimdi?");
    const cards = await screen.findAllByTestId("message-attachment");
    expect(cards).toHaveLength(2);
    expect(within(cards[1]!).queryByRole("button", { name: /^Sil/ })).not.toBeInTheDocument();
    await userEvent.click(within(cards[0]!).getByRole("button", { name: copy.deleteFor("not.txt") }));
    await confirmInDialog(CONFIRM);
    await closed();
    for (const card of cards) await waitFor(() => expect(card).toHaveTextContent(copy.inTrash));
    await waitFor(() => expect(cards[0]).toHaveFocus());
    expect(screen.getByRole("button", { name: "Durdur" })).toBeInTheDocument();
    await act(async () => stream.close());
  });
});

describe("accessibility and sinks", () => {
  it("has no axe violations with files in every state", async () => {
    bff({
      messages: {
        c1: [msg({ id: "u1", content: "x", attachments: [sent(), sent({ id: null, available: false })] })],
      },
      upload: (file) => (file.name === "bozuk.txt" ? json({ code: "attachment_busy" }, 409) : undefined),
    });
    await open();
    await pick(png(), text("bozuk.txt"), new File(["x"], "x.pdf"));
    await waitFor(() => expect(chips()[1]).toHaveAttribute("data-state", "failed"));
    const results = await axe.run(screen.getByTestId("chat-column"), {
      rules: { "color-contrast": { enabled: false } },
    });
    expect(results.violations.map((violation) => violation.id)).toEqual([]);
  });

  it("builds no data or object URL, and only the encoder touches a canvas", () => {
    const src = path.resolve(__dirname, "../..");
    for (const file of [
      "components/chat/AttachmentTray.tsx",
      "components/chat/MessageAttachments.tsx",
      "components/chat/useComposerAttachments.ts",
      "components/chat/Composer.tsx",
      "components/chat/ChatView.tsx",
      "components/chat/DeleteAttachmentDialog.tsx",
      "components/knowledge/SaveToKnowledgeDialog.tsx",
      "components/knowledge/KnowledgeCreateForm.tsx",
      "lib/api/attachments.ts",
      "lib/attachments/files.ts",
      "lib/attachments/encode-picture.ts",
    ]) {
      const source = readFileSync(path.join(src, file), "utf8");
      expect(source, file).not.toMatch(
        /createObjectURL|toDataURL|readAsDataURL|FileReader|["'`]data:|dangerouslySetInnerHTML|console\./,
      );
      if (!file.endsWith("encode-picture.ts")) expect(source, file).not.toMatch(/getContext|toBlob\(/);
    }
  });
});

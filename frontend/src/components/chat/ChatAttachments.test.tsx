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

const { holder } = vi.hoisted(() => ({
  holder: { type: "personal" as "personal" | "company" },
}));
vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "w1", name: "Alice", type: holder.type, role: "owner" },
    user: { id: "u1" },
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
    upload?: (file: File, signal?: AbortSignal | null) => Response | Promise<Response> | undefined;
    send?: (body: SentBody, url: string, init: RequestInit) => Response | undefined;
  } = {},
) {
  const state = {
    uploads: [] as File[],
    sends: [] as { url: string; body: SentBody }[],
    deletes: [] as string[],
    created: 0,
    statusUrls: [] as string[],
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
        truncated: false,
      };
      return json(row, 201);
    }
    if (url.startsWith("/api/attachments/") && method === "DELETE") {
      state.deletes.push(url);
      return new Response(null, { status: 204 });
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
  await screen.findByRole("button", { name: copy.addLabel });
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
    expect(await screen.findByRole("button", { name: copy.addLabel })).toBeEnabled();
    expect(screen.getByLabelText(copy.input)).toHaveAttribute("type", "file");
    expect(screen.getByLabelText(copy.input)).not.toHaveAttribute(
      "accept",
      expect.stringMatching(/pdf/i),
    );
    unmount();

    holder.type = "company";
    const asked = state.statusUrls.length;
    await open();
    expect(screen.queryByRole("button", { name: copy.addLabel })).not.toBeInTheDocument();
    expect(state.statusUrls).toHaveLength(asked);
  });

  it.each([
    [404, "attachments_disabled"],
    [403, "permission_denied"],
  ])("hides it on a %i %s", async (code, name) => {
    const state = bff({ status: () => json({ code: name }, code) });
    await open();
    await waitFor(() => expect(state.statusUrls.length).toBeGreaterThan(0));
    expect(screen.queryByRole("button", { name: copy.addLabel })).not.toBeInTheDocument();
  });

  it("keeps it when only the status read failed: the server checks everything anyway", async () => {
    bff({ status: () => json({}, 500) });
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
    await screen.findByRole("button", { name: copy.addLabel });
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
    await screen.findByRole("button", { name: copy.addLabel });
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

  it("refuses other types by name, PDF included, without an upload", async () => {
    const state = bff();
    await open();
    await pick(new File(["%PDF"], "fatura.pdf", { type: "application/pdf" }), text());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("“fatura.pdf”: Bu dosya türü eklenemiyor");
    await ready(1);
    expect(state.uploads.map((file) => file.name)).toEqual(["not.txt"]);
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
    expect(screen.getByRole("button", { name: copy.addLabel })).toHaveFocus();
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
    [{ personal_data_effect: "unavailable" }, "Bu sohbet kalıcı olarak özel olacak", /^$/, copy.dialog.unavailable],
  ])("variant %j", async (effects, title, absent, present) => {
    const { dialog } = await reachDialog(effects);
    expect(dialog).toHaveAccessibleName(title);
    expect(dialog.textContent).not.toMatch(absent);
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
        sent({ id: uuid(901), kind: "document", label: "uzun.txt", truncated: true }),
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
